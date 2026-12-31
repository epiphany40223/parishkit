"""Next year's starting file, read (#527): the round trip, and every bad file.

Pure tests without a database: a query would fail them. The file is the writer's
own, made from the full example (``campaign_setup_example``), as it is or changed.
"""

import base64
import hashlib
import io
import json
import random
import re
import tracemalloc
import zipfile
from copy import deepcopy
from itertools import combinations

import pytest
from PIL import Image

from parishkit.stewardship.accounts import campaign_setup_file as setup_file
from parishkit.stewardship.accounts import campaign_setup_reader as reader
from parishkit.stewardship.accounts.campaign_setup_compare import ParishSoft, compare
from parishkit.stewardship.accounts.campaign_setup_reader import SetupFileRefused, read
from parishkit.stewardship.accounts.content_schema import validate_content_records
from parishkit.stewardship.campaigns import report_values
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.report_values import BLOCK_LIMIT, REPORT_LIMIT
from parishkit.stewardship.reports.charts import CHARTS
from parishkit.stewardship.reports.report_blocks import REGISTRY
from parishkit.stewardship.reports.report_blocks.day_by_day import MAX_DAYS
from parishkit.stewardship.web.hosted_file_types import OOXML_MAIN

from . import campaign_setup_example as example
from .family_pages_cases import asked, boxes, choice, tick, written
from .hosted_file_samples import BROKEN_PICTURES
from .report_samples import report

FILE = example.SAMPLE.read_bytes()
SECTIONS = ("campaign_year", "parish", "campaign", "texts", "schedules", "reports")


def made():
    """The example's file as a value to change."""
    return json.loads(FILE)


def packed(value):
    """A changed value as the bytes of a file."""
    return json.dumps(value).encode()


def at(value, path):
    """The object that holds the last step of ``path``, and that step."""
    *steps, last = path
    for step in steps:
        value = value[step]
    return value, last


def changed(path, new):
    """The example with the value at ``path`` replaced, read."""
    value = made()
    inside, last = at(value, path)
    inside[last] = new
    return read(packed(value))


def said(lines):
    """Lines as ``{label: words}``, those with one label together."""
    found = {}
    for line in lines:
        found.setdefault(line.label, []).extend(line.words)
    return {label: " ".join(words) for label, words in found.items()}


def text(checked, key):
    """The checked text with this key, or None."""
    return next((one for one in checked.setup["texts"] if one["key"] == key), None)


def picture(key, data, **facts):
    """A picture's entry in the file."""
    return {
        "key": key,
        "name": None,
        "kind": "png",
        "width": 1,
        "height": 1,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data": base64.b64encode(data).decode(),
    } | facts


def place(value, key):
    """Where the picture ``key`` stands in the file."""
    return next(n for n, one in enumerate(value["pictures"]) if one["key"] == key)


def replaced(key, data, **facts):
    """The example with other bytes for the picture ``key``."""
    value = made()
    number = place(value, key)
    name = value["pictures"][number]["name"]
    value["pictures"][number] = picture(key, data, name=name, **facts)
    return value


def drawn(width, height, kind="PNG"):
    """An image of this size."""
    output = io.BytesIO()
    Image.new("RGB", (width, height), "navy").save(output, format=kind)
    return output.getvalue()


def test_the_round_trip():
    """What the writer writes comes back as the same setup, pictures included."""
    checked, value = read(FILE), made()
    assert {key: checked.setup[key] for key in SECTIONS} == {
        key: value[key] for key in SECTIONS
    }
    assert checked.sha256 == hashlib.sha256(FILE).hexdigest()
    assert json.loads(json.dumps(checked.setup)) == checked.setup
    assert [one.key for one in checked.pictures] == [
        one["key"] for one in value["pictures"]
    ]
    for one, row in zip(checked.pictures, value["pictures"], strict=True):
        source = base64.b64decode(row["data"])
        assert one.source_sha256 == row["sha256"] and one.name == row["name"]
        assert one.sha256 == hashlib.sha256(one.data).hexdigest()
        if one.kind == "pdf":
            assert one.data == source
            continue
        before, after = (Image.open(io.BytesIO(data)) for data in (source, one.data))
        assert before.size == after.size == (one.width, one.height)
        pixels = [image.convert("RGBA").tobytes() for image in (before, after)]
        assert pixels[0] == pixels[1]


def test_the_settings_come_back_as_the_old_site_stored_them():
    """``stored`` turns each setting into the configuration's own form."""
    old = example.document()["sections"]["campaigns"][0]["values"]
    campaign = read(FILE).setup["campaign"]
    found = dict(
        reader.stored(name, value)
        for name, value in campaign.items()
        if name != "artwork"
    )
    assert set(found) | {"artwork"} == set(setup_file.CAMPAIGN)
    for option in (*found["share_options"], *old["share_options"]):
        option.pop("id")
    assert found == {key: old[key] for key in found}


def test_the_reader_knows_every_key_that_the_writer_writes():
    """A setting that joins the writer fails here until the reader takes it."""
    names = {name for name, _writer in setup_file.CAMPAIGN.values()}
    assert set(reader._SETTINGS) == names
    assert "Settings that this release doesn't know" not in said(read(FILE).left)

    def compared(value, shape):
        """Each object of the example has exactly the keys of its shape."""
        if isinstance(shape, tuple):
            shape = next((one for one in shape if hasattr(one, "needed")), None)
        if isinstance(shape, list):
            rows = [value] if isinstance(value, dict) else value
            kept = {key for row in rows if isinstance(row, dict) for key in row}
            if isinstance(shape[0], reader._Object):
                known = shape[0].needed.keys() | shape[0].optional.keys()
                assert kept == known or not rows
                for row in rows:
                    for key in row:
                        compared(row[key], (shape[0].needed | shape[0].optional)[key])
        elif isinstance(shape, reader._Object) and value is not None:
            known = shape.needed | shape.optional
            assert value.keys() <= known.keys()
            for key in value:
                compared(value[key], known[key])

    compared(made(), reader.FILE)


def test_what_is_said_of_the_example():
    """Everything taken is named, and so is what a person should look at."""
    checked = read(FILE)
    taken = {line.label: line.words for line in checked.taken}
    assert taken["Texts of pages"] == ("Family welcome", "Our building")
    assert "Reminder: Last days" in taken["Emails"]
    assert taken["Report emails"] == ("Council report", "Weekly report")
    assert taken["Pictures and documents in texts"] == (
        "Guide to giving.pdf",
        "Parish map.png",
    )
    assert taken["Share options"] == ("Online", "Another way")
    assert said(checked.check) == {
        "Our building": "It holds: a telephone number (“202-555-0199”), "
        "a year (“1950”).",
        "No-reminders WorkGroup": "No reminders: last year's Families may still be "
        "in it.",
    }
    assert set(said(checked.left)) == {
        "Report email: Council report",
        "Report email: Weekly report",
    }


def test_a_link_to_last_years_site_is_named():
    """At this site's own address, or at an address that no file had."""
    value = made()
    value["texts"][0]["text"] += " https://same.example.org/ "
    value["texts"][13]["text"] += f" /files/{'x' * 43}"
    checked = read(packed(value), origin="https://same.example.org")
    assert "a link to last year's site" in said(checked.check)["Family welcome"]
    assert "a link to last year's site" in said(checked.check)["Our building"]


NESTED = b'{"format": "stewardship-campaign-setup", "format_version": %b}'


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "unreadable"),
        (b"%PDF-1.4\n%%EOF", "unreadable"),
        (b"\xff\xfe{\x00}\x00", "unreadable"),
        (b"\xef\xbb\xbf" + FILE, "unreadable"),
        (FILE[:-3], "unreadable"),
        (FILE[: len(FILE) // 2], "unreadable"),
        (b"[" * 1_000_000, "unreadable"),
        (b'{"a":' * 500_000, "unreadable"),
        (b'{"format": 1, "format": 2}', "unreadable"),
        (NESTED % b"NaN", "unreadable"),
        (NESTED % b"-Infinity", "unreadable"),
        (NESTED % (b"9" * 1_000_000), "unreadable"),
        (b"[]", "other"),
        (b"null", "other"),
        (b'{"name": "Something else"}', "other"),
        (b'{"format": ["stewardship-campaign-setup"]}', "other"),
        (NESTED % b"2", "newer"),
        (NESTED % b"1", "damaged"),
        (NESTED % b"0", "damaged"),
        (NESTED % b"1.0", "damaged"),
        (NESTED % b"true", "damaged"),
        (NESTED % b'"1"', "damaged"),
        (NESTED % b"1e999", "damaged"),
        (FILE.replace(b"Another way", b"\\ud800"), "damaged"),
        (FILE.replace(b"Another way", b"\\u0000"), "damaged"),
        (b" " * (reader.SETTINGS_LIMIT + 1), "unreadable"),
        (packed(made() | {"x": "a" * reader.SETTINGS_LIMIT}), "unreadable"),
        (packed(made() | {"x": 10**24}), "unreadable"),
        (b" " * (setup_file.FILE_LIMIT + 1), "too_large"),
    ],
)
def test_what_is_no_starting_file(data, code):
    """Each is refused in fixed words, and none can crash the reader."""
    with pytest.raises(SetupFileRefused) as caught:
        read(data)
    assert caught.value.code == code
    assert str(caught.value) == str(reader.REFUSALS[code])


@pytest.mark.parametrize(
    ("path", "new"),
    [
        (("made_on",), "3 November"),
        (("made_by",), ""),
        (("made_by",), "1.2\x07"),
        (("made_by",), "\u202e"),
        (("campaign_year",), "2055\n"),
        (("made_on",), "20541103"),
        (
            ("campaign", "family_pages"),
            {
                "order": ["people", "financial", "closing", "additional", "own_2"],
                "own": [{"id": 2, "title": "Our building"}],
            },
        ),
        (("texts", 13, "key"), "page.own_9"),
        (("texts", 13), {"key": "page.own_9", "kind": "page", "slot": "own_9",
                         "removed": False, "default": False, "subject": None,
                         "html": "<p>x</p>", "text": "x"}),
        (("campaign_year",), "x" * 65),
        (("parish",), []),
        (("parish", "logos", "icon"), "logo.large"),
        (("campaign", "modules"), "census"),
        (("campaign", "modules"), []),
        (("campaign", "modules"), ["census"]),
        (("campaign", "additional_information"), 1),
        (("campaign", "ministries"), [{"number": True, "name": "Choir"}]),
        (("campaign", "ministries", 0), {"number": 7}),
        (("campaign", "artwork", "images", "banner"), "file.map"),
        (("campaign", "share_options"), [[]] * 2001),
        (("texts", 0, "slot"), "review"),
        (("texts", 0, "kind"), "login"),
        (("texts", 0, "default"), True),
        (("texts", 1, "default"), False),
        (("texts", 0, "html"), None),
        (("texts", 1), "page.login_help"),
        (("texts", 15, "key"), "email.initial.01"),
        (("texts", 17, "key"), "email.reminder.1"),
        (("texts", 13), {"key": "page.own_2", "kind": "page", "slot": "own_2",
                         "removed": True}),
        (("schedules", 0, "kind"), "report"),
        (("schedules", 0, "text"), "email.reminder.1"),
        (("schedules", 0, "text"), "email.initial.9"),
        (("reports", 0, "blocks", 0, "options"), {"days": [[1]]}),
        (("pictures", 0, "size"), 71),
        (("pictures", 0, "sha256"), "0" * 64),
        (("pictures", 0, "data"), "AAAA"),
        (("pictures", 0, "data"), "not Base64!"),
        (("pictures", 0, "data"), "\u00e9"),
        (("pictures", 0, "data"), 1),
        (("pictures", 0, "data"), -1),
        (("pictures", 0, "kind"), "svg"),
        (("pictures", 1, "key"), "logo.favicon"),
        (("left_out",), {}),
    ],
)  # fmt: skip
def test_a_file_that_no_site_wrote_is_refused_whole(path, new):
    """A wrong type, a missing key, a digest or a reference that isn't right."""
    with pytest.raises(SetupFileRefused) as caught:
        changed(path, new)
    assert caught.value.code == "damaged"


def test_no_change_of_any_value_crashes_the_reader(caplog):
    """Every value of the file replaced by each kind of wrong one: the file is
    read or refused, and nothing of it is logged."""

    def paths(value, path=()):
        """The path of every value in ``value``."""
        steps = value if isinstance(value, dict) else range(len(value))
        for step in steps:
            yield (*path, step)
            if isinstance(value[step], dict | list) and value[step]:
                yield from paths(value[step], (*path, step))

    value, refused, count = made(), 0, 0
    for path in list(paths(value)):
        if path[-1] == "data" or (len(path) > 1 and path[0] == "texts" and path[1] > 1):
            continue
        inside, last = at(value, path)
        kept = inside[last]
        for new in (None, True, -1, 2**70, "", "\u202e{{ x", "9999-12-31", [], {}):
            inside[last] = new
            count += 1
            try:
                json.dumps(read(packed(value)).setup)
            except SetupFileRefused:
                refused += 1
        inside[last] = kept
    assert 0 < refused < count
    # The image library names a PNG's parts for its own developers.
    assert not [row for row in caplog.records if row.levelname != "DEBUG"]


def test_no_damaged_byte_crashes_the_reader():
    """Bytes changed at random, in the settings and in the pictures."""
    dice = random.Random(527)
    for _round in range(300):
        data = bytearray(FILE)
        for _byte in range(dice.randint(1, 4)):
            data[dice.randrange(len(data))] = dice.randrange(256)
        try:
            read(bytes(data))
        except SetupFileRefused:
            continue


@pytest.mark.parametrize("key", ["logo.icon", "artwork.banner", "file.map"])
def test_no_damaged_picture_crashes_the_reader(key):
    """The same inside the pictures, with digests that fit: one that can't be
    read is left out by name and the rest of the setup stays."""
    whole = base64.b64decode(made()["pictures"][place(made(), key)]["data"])
    dice, width = random.Random(key), 2 if key == "artwork.banner" else 1
    for _round in range(300):
        data = bytearray(whole)
        for _byte in range(dice.randint(1, 3)):
            data[dice.randrange(len(data))] = dice.randrange(256)
        data = bytes(data[: dice.randint(1, len(data))])
        checked = read(packed(replaced(key, data, width=width)))
        assert checked.setup["campaign"]["name"] == "Synthetic stewardship"


def test_an_unknown_setting_is_listed_and_never_taken():
    """At every depth; its name is shown without control characters, and what it
    holds, not at all."""
    value, secret = made(), "somebody@secret.example.org"
    for path in (
        ("users",),
        ("parish", "phone"),
        ("campaign", "status\u202e\n"),
        ("campaign", "financial", "bank"),
        ("texts", 0, "owner"),
        ("reports", 0, "schedule", "zone"),
        ("pictures", 0, "path"),
        ("left_out", "more"),
    ):
        inside, last = at(value, path)
        inside[last] = {"address": secret}
    checked = read(packed(value))
    line = next(one for one in checked.left if "doesn't know" in one.label)
    assert line.words == (
        "campaign.financial.bank",
        "campaign.status",
        "left_out.more",
        "parish.phone",
        "pictures.path",
        "reports.schedule.zone",
        "texts.owner",
        "users",
    )
    assert secret not in repr(checked)
    assert checked.setup == read(FILE).setup
    value["campaign"] |= {f"key{number}": 1 for number in range(50)}
    line = next(one for one in read(packed(value)).left if "know" in one.label)
    assert len(line.words) == 58 and len(set(line.words)) == 58


@pytest.mark.parametrize(
    ("path", "new", "label"),
    [
        (("parish", "palette"), "octarine", "Colors: octarine"),
        (("parish", "date_format"), "roman", "Date format: roman"),
        (("campaign", "timezone"), "Moon/Base", "Campaign time zone"),
        (("campaign", "end_date"), "2054-09-01", "Campaign dates"),
        (("campaign", "modules"), ["census", "financial", "ministry", "music"],
         "Campaign modules: music"),
        (("campaign", "families", "rule"), "everybody", "Families in this campaign"),
        (("campaign", "ministry_leader_roles"), ["Leader", "leader"],
         "Ministry leader roles"),
        (("campaign", "ministry_inactive_roles"), ["leader"],
         "Roles that don't count as active"),
        (("campaign", "financial", "end"), "2055-06-30",
         "Commitment period and funds"),
        (("campaign", "share_options", 1, "label"), "{{ family_code }}",
         "Share options: {{ family_code }}"),
        (("campaign", "family_pages", "own", 0, "title"), "\u200b", ""),
        (("campaign", "family_pages", "order"), ["own_2", "people", "closing"],
         "Order of the pages"),
        (("campaign", "artwork", "hide_banner"), ["fax"], "Emails: fax"),
        (("schedules", 2, "date"), "2054-12-24",
         "Scheduled email: 2054-12-24 09:00:00"),
        (("schedules", 2, "time"), "9 am", "Scheduled email: 2054-10-20 9 am"),
        (("reports", 0, "as_of"), "whenever", "Report email: Council report"),
        (("reports", 0, "blocks", 0, "version"), 99, "Report email: Council report"),
        (("reports", 1, "name"), "council  REPORT", "Report email: council  REPORT"),
        (("reports", 0, "intro_html"), "<p>{{ family_code }}</p>",
         "Report email: Council report"),
    ],
)  # fmt: skip
def test_what_this_release_refuses_is_left_out_alone(path, new, label):
    """It is named, and everything else is taken over."""
    checked = changed(path, new)
    assert label in said(checked.left)
    before, after = read(FILE).setup, checked.setup
    same = [key for key in SECTIONS if before[key] == after[key]]
    assert len(same) >= len(SECTIONS) - 2
    wrong = [key for key in before["campaign"]
             if before["campaign"][key] != after["campaign"].get(key)]  # fmt: skip
    # An own page takes its question and "cannot attend Mass" along.
    along = {"family_boxes", "family_questions"} if path[1] == "family_pages" else set()
    assert set(wrong) <= {path[1], "start_date", "end_date"} | along


def test_a_report_loses_a_part_and_not_the_rest():
    """A block that this release lacks goes; the report stays with the others."""
    value = made()
    value["reports"][1]["blocks"].append(
        {"block": "horoscope", "version": 1, "options": {}}
    )
    value["reports"][1]["recipients"] += ["council@report.example.org"]
    checked = read(packed(value))
    assert checked.setup["reports"] == made()["reports"]
    assert (
        "Its part “horoscope” is left out: this release can't use it."
        in said(checked.left)["Report email: Weekly report"]
    )
    assert "council@report.example.org" not in repr(checked.setup)


def every_report():
    """Report emails that together have each value that a report can have here."""
    options = {
        "participation_charts": [
            {"charts": [*some]}
            for count in range(1, len(CHARTS) + 1)
            for some in combinations(CHARTS, count)
        ],
        "day_by_day": [{"days": 1}, {"days": MAX_DAYS}],
    }
    # A block's option that no line above has would not be tried.
    assert {key for key, block in REGISTRY.items() if block.options} == {*options}
    blocks = [
        {"block": key, "version": block.version, "options": one}
        for key, block in REGISTRY.items()
        for one in ({}, *options.get(key, ()))
    ]
    days = {"from": "2054-10-05", "until": "2054-11-05"}
    repeats = [
        {"frequency": "daily", "from": first, "until": last}
        for first in (*report_values.FROM_BOUNDS, days["from"])
        for last in (*report_values.UNTIL_BOUNDS, days["until"])
    ] + [{"frequency": "weekly", "weekdays": [*range(7)]} | days]
    schedules = [
        {"type": "once", "date": "2054-10-15", "time": "00:00:00"},
        *({"type": "repeat", "time": "23:59:59"} | one for one in repeats),
    ]
    contents = [
        {},
        {"subject": "S" * 254, "intro_html": "<p>é “q” 🎉</p>", "intro_text": "é 🎉"},
    ]
    for number in range(max(len(blocks), len(schedules))):
        yield report(
            campaign_id=example.CAMPAIGN,
            name=f"{number} ".ljust(report_values.NAME_LIMIT, "n"),
            schedule=schedules[number % len(schedules)],
            blocks=[blocks[number % len(blocks)]],
            as_of=report_values.AS_OF[number % 2],
            slot_basis=report_values.SLOT_BASES[number // 2 % 2],
            content_required=number % 3 == 0,
            recipients=[{"group": one} for one in report_values.GROUPS[number % 3 :]]
            or [{"group": "staff"}],
            **contents[number % 2],
        )


def test_every_report_that_a_site_can_have_is_read_as_it_was():
    """What the portal's own check admits, the writer writes and the reader takes."""
    reports = [*every_report()]
    for start in range(0, len(reports), REPORT_LIMIT):
        some = reports[start : start + REPORT_LIMIT]
        for values in some:
            report_values.report_values(values)
        document = example.document()
        rows = document["sections"]["schedules"]
        rows[:] = [row for row in rows if row["values"]["kind"] != "report"] + [
            {"id": example.identifier(500 + number), "values": values}
            for number, values in enumerate(some)
        ]
        setup = example.planned(document)
        data, _setup = setup_file.write(setup, example.read, **example.MADE)
        checked = read(data)
        assert len(checked.setup["reports"]) == len(some)
        assert checked.setup["reports"] == setup.content["reports"]
        assert not [line for line in checked.left if "Report email" in line.label]


def test_every_schedule_that_a_site_can_have_is_read_as_it_was():
    """At both ends of the campaign and of a day, and one whose email isn't there."""
    document = example.document()
    rows = document["sections"]["schedules"]
    first, *_others = [row for row in rows if row["values"]["kind"] == "initial"]
    first["values"]["time"] = "00:00:00"
    late = {"kind": "reminder", "date": "2054-10-31", "time": "23:59:59"}
    gone = late | {"date": "2054-10-30", "template_version": example.identifier(999)}
    rows += [
        {"id": example.identifier(600 + number), "values": first["values"] | change}
        for number, change in enumerate(
            (late | {"template_version": example.identifier(44)}, gone)
        )
    ]
    setup = example.planned(document)
    data, _setup = setup_file.write(setup, example.read, **example.MADE)
    checked = read(data)
    assert len(checked.setup["schedules"]) == 5
    assert checked.setup["schedules"] == setup.content["schedules"]
    assert not [line for line in checked.left if "Scheduled email" in line.label]


@pytest.mark.parametrize(
    "charts",
    [["x"] * 51, ["x" * 101], [1], [["pledges"]], {"pledges": True}, ["\x00"]],
)
def test_an_option_is_no_place_for_much(charts):
    """A list that no site writes is damage, like any other wrong type."""
    with pytest.raises(SetupFileRefused) as caught:
        changed(
            ("reports", 0, "blocks", 0),
            {
                "block": "participation_charts",
                "version": 1,
                "options": {"charts": charts},
            },
        )
    assert caught.value.code == "damaged"


def test_a_choice_that_this_release_does_not_know_leaves_the_block_out():
    """A list of texts is the right type, so only that part goes."""
    value = made()
    value["reports"][1]["blocks"].append(
        {
            "block": "participation_charts",
            "version": 1,
            "options": {"charts": ["horoscope"]},
        }
    )
    checked = read(packed(value))
    assert checked.setup["reports"] == made()["reports"]
    words = said(checked.left)["Report email: Weekly report"]
    assert "Its part “Participation charts” is left out" in words


def test_a_refused_text_becomes_the_default():
    """A built-in page and an email get this release's own text, and the words name
    the placeholder; a text no page here has is left out."""
    value = made()
    value["texts"][0]["html"] = "<p>Dear {{ family_nickname }}</p>"
    value["texts"][15]["html"] = value["texts"][15]["text"] = "No code."
    value["texts"][2] |= {"key": "page.lobby", "slot": "lobby"}
    checked = read(packed(value))
    for key in ("page.welcome", "email.initial.1"):
        assert text(checked, key)["default"] is True
        assert "html" not in text(checked, key)
    assert text(checked, "page.lobby") is None
    left = said(checked.left)
    assert "{{ family_nickname }}" in left["Family welcome"]
    assert "own text takes its place" in left["Family welcome"]
    assert left["page.lobby"] == "This release doesn't have it."
    assert "Initial invitation: {{ parish_name }} campaign" in left
    # The invitation is still what its schedule sends.
    assert checked.setup["schedules"] == made()["schedules"]
    # And the files that only the refused text used stay behind.
    assert left["Parish map.png"] == "No text that is taken over uses it."
    assert not any(one.key.startswith("file.") for one in checked.pictures)


@pytest.mark.parametrize("how", ["refused", "absent"])
def test_an_own_page_without_its_text_is_left_out(how):
    """There is no default for it; its number is never given again."""
    value = made()
    if how == "refused":
        value["texts"][13]["html"] = "<p>{{ family_nickname }}</p>"
    else:
        value["texts"].pop(13)
    checked = read(packed(value))
    pages = checked.setup["campaign"]["family_pages"]
    assert pages["own"] == [] and pages["last_id"] == 4
    assert pages["order"] == ["people", "financial", "closing", "additional"]
    assert "Our building" in said(checked.left)
    campaign_values(reader._PLAIN | {"family_pages": pages})


def test_texts_that_are_removed_or_default_stay_so():
    """No default comes back for a page whose text was taken away."""
    value = made()
    value["texts"][0] = {"key": "page.welcome", "kind": "page", "slot": "welcome",
                         "removed": False, "default": True}  # fmt: skip
    checked = read(packed(value))
    assert checked.setup["texts"] == value["texts"]
    taken = said(checked.taken)
    assert "Closing page" in taken["Pages without a text, as last year"]
    assert taken["Texts in this release's own words"] == "Family welcome"


def test_html_is_what_the_editor_would_save():
    """Scripts, handlers and unsafe links go, and a person is told."""
    checked = changed(
        ("texts", 13, "html"),
        '<p onclick="x()">Hello<script>alert(1)</script> '
        '<a href="javascript:x()">you</a><img src="https://e.example/p.png"></p>',
    )
    html = text(checked, "page.own_2")["html"]
    assert "Hello" in html
    for piece in ("script", "onclick", "alert", "<img"):
        assert piece not in html
    assert "javascript: link target" in said(checked.check)["Our building"]


DEEP = (
    "<ul><li>", "<em>", "<em title='</em>'>", '<div title="</div>">',
    "<div><!--</div>-->", '<b title="</b>">', '<blockquote title="</blockquote>">',
    "<center>", "<P>",
)  # fmt: skip


@pytest.mark.parametrize("place", ["text", "introduction"])
@pytest.mark.parametrize("html", DEEP)
def test_tags_without_end(html, place, monkeypatch):
    """Whatever hides them: nothing deep is taken over, nothing else than a refusal
    leaves the reader, and the sanitizer meets one such text at most."""
    value, seen = made(), []
    many = html * (120_000 // len(html))
    if place == "text":
        for number in range(3, 23):
            value["texts"].append(
                value["texts"][17] | {"key": f"email.reminder.{number}", "html": many}
            )
    else:
        report = value["reports"][0]
        value["reports"] = [
            report | {"name": f"Report {number}", "intro_html": many}
            for number in range(20)
        ]
    prepare = reader.prepare_content

    def counted(html, **more):
        """Note each long text that reaches the sanitizer."""
        seen.extend([1] * (len(html) > 100_000))
        return prepare(html, **more)

    monkeypatch.setattr(reader, "prepare_content", counted)
    try:
        checked = read(packed(value))
    except SetupFileRefused as refused:
        assert refused.code == "damaged"
    else:
        assert not seen
        assert many[:50] not in repr(checked.setup)
    assert len(seen) <= 1


@pytest.mark.parametrize("count", [100, 101])
def test_the_deepest_text(count):
    """Counted in what the sanitizer gives, whatever an attribute holds."""
    value = made()
    value["texts"][13]["html"] = (
        '<em title="</em>">' * (count - 1) + "x" + "</em>" * (count - 1)
    )
    value["texts"][13]["html"] = f"<p>{value['texts'][13]['html']}</p>"
    if count == 100:
        assert text(read(packed(value)), "page.own_2")
        return
    with pytest.raises(SetupFileRefused):
        read(packed(value))


@pytest.mark.parametrize("error", [RecursionError, MemoryError])
def test_running_out_of_room_is_a_refusal(error, monkeypatch):
    """The last net; a mistake of our own is not caught by it."""

    def fail(*_given):
        """What Python raises when it has no room left."""
        raise error

    monkeypatch.setattr(reader, "_campaign", fail)
    with pytest.raises(SetupFileRefused):
        read(FILE)


def test_a_file_that_was_left_out_is_named_and_unlinked():
    """The words of its link stay; with the file in Hosted files the link does."""
    value = made()
    row = value["pictures"].pop(place(value, "file.guide"))
    value["left_out"]["pictures"] = [
        {"key": "file.guide", "name": row["name"], "size": 24, "reason": "no_room"}
    ]
    checked = read(packed(value))
    welcome = text(checked, "page.welcome")
    assert welcome["html"].startswith("<p>See the guide and the <a href=")
    assert welcome["text"] == "See the guide  and the map {{ file.map }}."
    assert said(checked.left)["Guide to giving.pdf"] == (
        "It was too large for the file. These texts lose it: Family welcome. To "
        "keep it, upload it to Hosted files with the placeholder name “guide”, "
        "then open this page again."
    )
    kept = read(packed(value), hosted={"guide": "pdf"})
    assert text(kept, "page.welcome") == made()["texts"][0]
    assert "Guide to giving.pdf" not in said(kept.left)


def test_a_picture_that_is_a_document_is_said():
    """No save by hand takes it, so the default does; the person is told why."""
    checked = changed(("texts", 0, "html"), '<p>Map <img src="{{ file.guide }}"></p>')
    assert "is a document, not an image" in said(checked.left)["Family welcome"]
    assert checked.setup["texts"][0]["default"]


def macros():
    """A Word document with a macro part."""
    output = io.BytesIO()
    kind = next(name for name, short in OOXML_MAIN.items() if short == "docx")
    with zipfile.ZipFile(output, "w") as package:
        package.writestr(
            "[Content_Types].xml", f'<Types><Override ContentType="{kind}"/></Types>'
        )
        package.writestr("word/vbaProject.bin", "x")
    return output.getvalue()


@pytest.mark.parametrize(
    ("data", "facts", "why"),
    [
        (macros(), {"kind": "docx", "width": None, "height": None}, "macros"),
        (b"MZ program", {"kind": "pdf", "width": None, "height": None}, "accept"),
        (drawn(3, 3), {"kind": "jpeg", "width": 3, "height": 3}, "accept"),
        (drawn(3, 3), {"width": 2, "height": 2}, "accept"),
        (drawn(4000, 4000), {"width": 4000, "height": 4000}, "accept"),
        (b"\x89PNG\r\n\x1a\n", {}, "accept"),
    ],
    # Named here: the document's bytes hold the time, and CI splits tests by name.
    ids=["macros", "program", "other-kind", "other-size", "too-large", "cut-off"],
)
def test_a_file_is_judged_by_its_own_bytes(data, facts, why):
    """Whatever it is called; its link goes and the text stays."""
    checked = read(packed(replaced("file.map", data, **facts)))
    assert why in said(checked.left[:1])["Parish map.png"]
    assert "map" not in {one.key for one in checked.pictures}
    assert "file.map" not in text(checked, "page.welcome")["html"]


def test_pictures_are_encoded_again():
    """Nothing beside the pixels survives, and a JPEG stays one."""
    data = drawn(8, 4, "JPEG") + b"something hidden"
    facts = {"kind": "jpeg", "width": 8, "height": 4}
    checked = read(packed(replaced("file.map", data, **facts)))
    found = next(one for one in checked.pictures if one.key == "file.map")
    assert (found.kind, found.width, found.height) == ("jpeg", 8, 4)
    assert b"hidden" not in found.data and found.sha256 != found.source_sha256


@pytest.mark.parametrize("size", ["icon", "large"])
def test_a_missing_logo_size_leaves_this_sites_logos(size):
    """A site has every size, so the others are no use alone."""
    value = made()
    value["pictures"].pop(place(value, f"logo.{size}"))
    checked = read(packed(value))
    assert checked.setup["parish"]["logos"] is None
    assert not any(one.key.startswith("logo.") for one in checked.pictures)
    assert "This site keeps its own" in said(checked.left)["Parish logos"]


@pytest.mark.parametrize("key", ["logo.large", "artwork.welcome", "file.map"])
@pytest.mark.parametrize("name", BROKEN_PICTURES)
def test_a_broken_picture_is_left_out(name, key):
    """Its digest is right and Pillow fails on it with Python's own errors."""
    data = BROKEN_PICTURES[name]
    facts = {}
    if name != "png-without-pixels":
        facts = {"width": 4, "height": 2, "kind": "jpeg"}
        facts["kind"] = "jpeg" if key == "file.map" else "png"
    checked = read(packed(replaced(key, data, **facts)))
    assert key not in {one.key for one in checked.pictures}
    assert checked.setup["campaign"]["name"] == "Synthetic stewardship"


def test_a_campaign_image_that_is_not_there_loses_its_place():
    """One of the wrong shape too: a banner is wide."""
    value = replaced("artwork.banner", drawn(4, 4), width=4, height=4)
    value["pictures"].pop(place(value, "artwork.closing"))
    value["pictures"].append(picture("artwork.attic", example.png(1)))
    checked = read(packed(value))
    assert set(checked.setup["campaign"]["artwork"]["images"]) == {
        "welcome",
        "member",
        "financial",
    }
    left = said(checked.left)
    assert left["artwork.attic"] == "Nothing in the file uses it."
    assert {"Closing page icon", "Banner (top of the Family emails only)"} <= set(left)


def test_another_program_may_have_written_the_json():
    """Escaped slashes and other spacing are the same file, bytes and all."""
    plain = json.dumps(made(), separators=(",", ":")).replace("/", "\\/")
    assert read(plain.encode()).setup == read(FILE).setup


def test_the_check_page_is_never_given_markup():
    """What the lines hold of the file is plain text, for the page to escape."""
    checked = changed(("campaign", "name"), "<script>office@example.org</script>")
    assert checked.setup["campaign"]["name"].startswith("<script>")
    lines = (*checked.taken, *checked.check, *checked.left)
    assert all(
        type(word) is str for line in lines for word in (line.label, *line.words)
    )


SAME = ParishSoft(
    ministries={7: "Choir", 12: " Greeters\t"},
    funds={1: "Offertory", 2: "Building"},
    family_groups={3: "Parishioners"},
    roles=("leader", "Past  member", None),
)


def test_what_parishsoft_still_has():
    """The same number and name, cleaned as the writer did, may be ticked."""
    found = compare(read(FILE).setup, SAME)
    assert found.numbers == {
        "ministries": [7, 12],
        "funds": [1],
        "comparison_funds": [1],
        "family_groups": [3],
    }
    # The old site never knew the second fund's name.
    assert said(found.gone) == {
        "Comparison financial period funds": "Fund 2 (now called Building)"
    }
    assert said(found.others) == {"Pledge funds": "Building"}
    assert found.families is True


def test_what_parishsoft_has_no_more():
    """Named, with what is there instead, and never matched by number alone."""
    source = ParishSoft(
        ministries={7: "Bell ringers", 13: "Greeters", 14: "Altar"},
        family_groups={3: "Visitors"},
    )
    found = compare(read(FILE).setup, source)
    assert not any(found.numbers.values())
    assert found.families is False
    gone = {line.label: line.words for line in found.gone}
    assert gone["Included Ministries"] == (
        "Choir (now called Bell ringers)",
        "Greeters (now with another number)",
    )
    # It can't be chosen again (#4465). An inactive fund isn't among the names.
    assert gone["Pledge funds"] == (
        "Offertory (no longer in ParishSoft, or inactive there)",
    )
    empty = compare(read(FILE).setup, ParishSoft()).gone
    all_gone = {line.label: line.words for line in empty}
    assert "Choir (no longer in ParishSoft)" in all_gone["Included Ministries"]
    assert all_gone["Families in this campaign"] == (
        "Parishioners (no longer in ParishSoft)",
    )
    assert gone["Families in this campaign"] == ("Parishioners (now called Visitors)",)
    assert gone["Ministry leader roles"] == ("Leader",)
    assert gone["Roles that don't count as active"] == ("Past member",)
    assert said(found.others) == {"Included Ministries": "Altar Greeters"}


@pytest.mark.parametrize(("groups", "ready"), [({5: "Active"}, True), ({}, False)])
def test_a_usual_families_rule_needs_its_group(groups, ready):
    """A preset names its groups; the choice of Families without a group is no
    group of ParishSoft's."""
    value = made()
    value["campaign"]["families"] = {"rule": "active_parishioners"}
    setup = read(packed(value)).setup
    assert compare(setup, ParishSoft(family_groups=groups)).families is ready
    none = made()
    none["campaign"]["families"]["family_groups"] = [
        {"number": 0, "name": "(No Family Group)"}
    ]
    assert compare(read(packed(none)).setup, ParishSoft()).families is True


def test_a_campaign_with_little_set():
    """The least that a site writes is read, and compared with no data."""
    value = made()
    campaign = value["campaign"]
    needed = reader.FILE.needed["campaign"].needed
    value["campaign"] = {key: campaign[key] for key in campaign if key in needed} | {
        "financial": None,
        "year_label": None,
        "share_options": [],
        "ministries": [],
    }
    value["texts"].pop(13)
    value["schedules"] = value["reports"] = []
    checked = read(packed(value))
    assert checked.setup["campaign"] == value["campaign"]
    found = compare(checked.setup, ParishSoft())
    assert (found.gone, found.others, found.families) == ((), (), False)


def full(emoji=""):
    """A file near the limit: two large documents, and an emoji in a text."""
    value = made()
    value["texts"][13]["text"] += emoji
    row = value["pictures"][place(value, "file.guide")]
    for number, size in enumerate((10 * setup_file.MIB, 10 * setup_file.MIB - 5000)):
        data = b"%PDF-1.4\n" + bytes([65 + number]) * (size - 15) + b"\n%%EOF"
        slug = f"large-{number}"
        value["pictures"].append(
            deepcopy(row) | picture(f"file.{slug}", data, name=slug + ".pdf",
                                    kind="pdf", width=None, height=None)
        )  # fmt: skip
        value["texts"][0]["text"] += f" {{{{ file.{slug} }}}}"
    return json.dumps(value, ensure_ascii=False).encode()


@pytest.mark.parametrize("emoji", ["", "\U0001f600"])
def test_a_full_file_costs_its_pictures_and_little_more(emoji):
    """Beside the upload itself, the pictures as bytes and one copy of the largest,
    whatever the texts hold."""
    data = full(emoji)
    assert 26 * setup_file.MIB < len(data) <= setup_file.FILE_LIMIT
    tracemalloc.start()
    try:
        checked = read(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert sum(len(one.data) for one in checked.pictures) > 19 * setup_file.MIB
    assert peak < 32 * setup_file.MIB


@pytest.mark.parametrize(
    "data",
    [
        b"{" + b'"data":"",' * 2_000_000 + b'"a":0}',
        b'{"x":[' + b'{"data":""},' * 2_000_000 + b"0]}",
    ],
)
def test_many_empty_pictures_cost_nothing(data):
    """More than any list may have are refused before anything is kept of them."""
    tracemalloc.start()
    try:
        with pytest.raises(SetupFileRefused):
            read(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 2 * setup_file.MIB


@pytest.mark.parametrize("count", [BLOCK_LIMIT, BLOCK_LIMIT + 1])
def test_an_introduction_is_sanitized_once_for_all_blocks(count, monkeypatch):
    """However many blocks there are; more than a report can have refuse it."""
    value, seen = made(), []
    report = value["reports"][0]
    report["intro_html"] = "<p>ab</p>" * 100
    report["blocks"] = report["blocks"] * count
    for module in (reader, report_values):
        prepare = module.prepare_content

        def counted(html, prepare=prepare, **more):
            """Note each time that the introduction is sanitized."""
            seen.extend([1] * (html == report["intro_html"]))
            return prepare(html, **more)

        monkeypatch.setattr(module, "prepare_content", counted)
    checked = read(packed(value))
    assert "Report email: Council report" in said(checked.left)
    assert len(seen) == (2 if count == BLOCK_LIMIT else 0)


def test_only_as_many_reports_as_a_campaign_can_have():
    """The rest are named."""
    value = made()
    report = value["reports"][0]
    value["reports"] = [
        report | {"name": f"Report {number}"} for number in range(REPORT_LIMIT + 1)
    ]
    checked = read(packed(value))
    assert len(checked.setup["reports"]) == REPORT_LIMIT
    left = said(checked.left)[f"Report email: Report {REPORT_LIMIT}"]
    assert left == f"A campaign has at most {REPORT_LIMIT}."


def test_only_as_many_files_as_a_site_can_have(monkeypatch):
    """The rest are named, and the text keeps its words."""
    monkeypatch.setattr(reader, "MAX_FILES", 1)
    checked = read(FILE)
    assert [one.key for one in checked.pictures if one.name] == ["file.guide"]
    assert "at most 1 files" in said(checked.left)["Parish map.png"]


def test_what_a_report_loses_is_named():
    """Markup that the sanitizer takes out, and recipients that aren't groups."""
    value = made()
    value["reports"][0] |= {
        "intro_html": '<p onclick="x()">Hi</p>',
        "recipients": ["council@report.example.org"],
    }
    checked = read(packed(value))
    report = checked.setup["reports"][0]
    assert report["intro_html"] == "<p>Hi</p>"
    assert report["recipients"] == ["administrators"]
    label = "Report email: Council report"
    assert "It goes to the Administrators." in said(checked.check)[label]
    assert "Recipients that aren't groups are left out." in said(checked.left)[label]
    assert "council@" not in repr(checked)


@pytest.mark.parametrize(
    ("modules", "lost"),
    [
        (["census", "financial", "ministry2"], {"ministries": []}),
        (["census", "money", "ministry"], {"financial": None, "share_options": []}),
        (["money"], {"ministries": [], "financial": None, "share_options": []}),
    ],
)
def test_a_module_that_is_gone_takes_its_settings_along(modules, lost):
    """Named, and the rest of the file is still good."""
    checked = changed(("campaign", "modules"), modules)
    campaign = checked.setup["campaign"]
    assert {key: campaign[key] for key in lost} == lost
    assert campaign["modules"] == [
        one for one in modules if one in ("census", "financial", "ministry")
    ]
    left = said(checked.left)
    assert {str(reader.LABELS[key]) for key in lost} <= set(left)
    assert checked.setup["texts"] == made()["texts"]


def test_scheduled_emails_need_the_campaigns_dates():
    """Without them nothing is wrong with the emails, and that isn't said."""
    checked = changed(("campaign", "end_date"), "2054-09-01")
    assert checked.setup["schedules"] == []
    assert said(checked.left)["Scheduled emails"] == "They need the campaign's dates."
    assert not any("Scheduled email:" in line.label for line in checked.left)


def test_direction_characters_are_taken_out_of_the_year():
    """A year's label may hold them; what a page shows of the file does not."""
    assert changed(("campaign_year",), "\u202e2055").setup["campaign_year"] == "2055"


def test_a_placeholder_in_the_plain_text_alone_is_named():
    """The person can't see it in the email text."""
    checked = changed(("texts", 14, "text"), "Hello {{ nope }}")
    assert "{{ nope }}" in said(checked.left)["Confirmation email"]


def test_what_belongs_to_a_module_that_is_off_is_not_compared():
    """Every Ministry and fund would be one that nobody chose."""
    setup = deepcopy(read(FILE).setup)
    setup["campaign"] |= {"modules": ["census"], "ministries": [], "financial": None}
    assert compare(setup, SAME).others == ()


def designed(*rows, last=None, on="own_2", texts=(), **more):
    """The example, read, with these questions, "cannot attend Mass" on the page
    ``on``, other settings, and other HTML for texts by their key."""
    value = made()
    value["campaign"] |= {
        "family_questions": asked(*rows, last=last),
        "family_boxes": boxes("cannot_give", page=on),
    } | more
    for key, html in dict(texts).items():
        index = next(i for i, one in enumerate(value["texts"]) if one["key"] == key)
        entry = value["texts"][index]
        if html is None:
            value["texts"][index] = {
                name: entry[name] for name in ("key", "kind", "slot")
            } | {"removed": True}
        else:
            plain = re.sub("</?p>", " ", html).strip()
            blank = {"subject": None} | entry
            value["texts"][index] = blank | {
                "removed": False, "default": False, "html": html, "text": plain,
            }  # fmt: skip
    checked = read(packed(value))
    holds_together(checked.setup)
    return checked


def holds_together(setup):
    """Everything at once passes what saving it on a site would check."""
    campaign, one = setup["campaign"], "00000000-0000-0000-0000-000000000001"
    plain = {name: value for name, value in campaign.items() if name != "artwork"}
    values = reader._PLAIN | dict(
        reader.stored(name, value) for name, value in plain.items() if value is not None
    )
    campaign_values(values)
    written_texts = [entry for entry in setup["texts"] if "html" in entry]
    closing = next(entry for entry in setup["texts"] if entry["key"] == "page.closing")
    if not closing["removed"] and closing["default"]:
        written_texts.append(
            {"kind": "page", "slot": "closing", "subject": None,
             "html": "<p>x</p>", "text": "x"}
        )  # fmt: skip
    records = [
        {
            "id": f"{one[:-3]}{number:03}",
            "values": {name: entry[name] for name in reader._CONTENT}
            | {"campaign_id": one},
        }
        for number, entry in enumerate(written_texts)
    ]
    versions = {
        row["values"]["slot"]: row["id"]
        for row in records
        if row["values"]["slot"] == "closing"
    }
    values |= {"content_versions": versions}
    validate_content_records(
        {
            "sections": {
                "campaigns": [{"id": one, "values": values}],
                "content": records,
            }
        }
    )


OWN = "<p>Words.</p><p>{{ part.mass }}</p><p>{{ part.question_3 }}</p>"
CARS = "Question “How do you come to Mass?”"
VISIT = "Question “I want a visit”"
NO_PAGE = "The page that it was on isn't there."
BACK = "Page of “Cannot attend Mass”"


def test_questions_and_boxes_are_taken_with_their_places():
    """With their own IDs, which the texts name."""
    rows = (choice(3, 1, 4, last=5, page="own_2", mandatory=True), tick(1), written(6))
    welcome = "<p>Hello.</p><p>{{ part.question_1 }}</p>"
    texts = {"page.own_2": OWN, "page.welcome": welcome}
    checked = designed(*rows, last=7, texts=texts)
    campaign = checked.setup["campaign"]
    assert campaign["family_questions"] == asked(*rows, last=7)
    assert campaign["family_boxes"] == boxes("cannot_give", page="own_2")
    assert text(checked, "page.own_2")["html"] == OWN
    assert text(checked, "page.welcome")["html"] == welcome
    taken = said(checked.taken)
    assert taken["Boxes that are off"] == "Cannot contribute financially"
    assert "How do you come to Mass?" in taken["Your own questions"]
    assert not {CARS, VISIT, BACK, "Our building"} & set(said(checked.left))


@pytest.mark.parametrize("how", ["title", "text"])
def test_an_own_page_takes_its_questions_along(how):
    """And "cannot attend Mass" goes back to Welcome; other questions stay."""
    pages = deepcopy(made()["campaign"]["family_pages"])
    html = "<p>{{ family_nickname }}</p>" if how == "text" else OWN
    if how == "title":
        pages["own"][0]["title"] = "\u200b"
    checked = designed(
        choice(3, page="own_2"), tick(1), family_pages=pages, texts={"page.own_2": html}
    )
    campaign, left = checked.setup["campaign"], said(checked.left)
    assert campaign["family_questions"] == asked(tick(1), last=3)
    assert campaign["family_boxes"] == boxes("cannot_give")
    assert left[CARS] == NO_PAGE
    assert left[BACK] == f"{NO_PAGE} The box is on the Welcome page again."


def test_a_missing_module_takes_its_questions_along():
    """Its page isn't in the form."""
    checked = designed(
        choice(3, page="financial"), tick(1), on="financial",
        modules=["census", "money", "ministry"],
        texts={"page.financial": "<p>Hi.</p><p>{{ part.question_3 }}</p>"},
    )  # fmt: skip
    assert checked.setup["campaign"]["family_questions"] == asked(tick(1), last=3)
    assert checked.setup["campaign"]["family_boxes"] == boxes("cannot_give")
    left = said(checked.left)
    assert left[CARS] == NO_PAGE and BACK in left
    assert text(checked, "page.financial")["html"] == "<p>Hi.</p>"
    assert any(CARS in words for name, words in left.items() if name != CARS)


@pytest.mark.parametrize(
    ("closing", "stays"),
    [
        (None, False),
        ("<p>{{ part.question_3 }}</p>", True),
        ("<p>Thanks.</p><p>{{ part.question_3 }}</p>", True),
    ],
)
def test_a_question_needs_a_closing_page(closing, stays):
    """Without a text the form has no such page. One without words of its own is
    refused, and this release's own text has some."""
    checked = designed(
        choice(3, page="closing"), on="closing", texts={"page.closing": closing}
    )
    campaign, left = checked.setup["campaign"], said(checked.left)
    assert bool(campaign["family_questions"]["questions"]) == stays
    assert (campaign["family_boxes"]["attend_page"] == "closing") == stays
    assert (CARS in left) == (BACK in left) == (not stays)
    default = closing == "<p>{{ part.question_3 }}</p>"
    assert text(checked, "page.closing").get("default", False) == default


@pytest.mark.parametrize("key", ["page.welcome", "email.confirmation"])
def test_a_text_loses_the_place_of_what_isnt_on_its_page(key):
    """The place alone, by the question's words; the text's own words stay."""
    away = ("question_3", "question_9", "mass", "horoscope")
    html = "<p>Hello.</p>" + "".join(f"<p>{{{{ part.{one} }}}}</p>" for one in away)
    html += "<ul><li>One {{ part.mass }}</li></ul>"
    checked = designed(choice(3, page="own_2"), tick(1), texts={key: html})
    kept = text(checked, key)
    assert kept["html"] == "<p>Hello.</p><ul><li>One </li></ul>"
    assert "part." not in kept["text"]
    name = {"page.welcome": "Family welcome"}.get(key, "Confirmation email")
    assert said(checked.left)[name] == (
        f"It placed what isn't on this page: {CARS}, {{{{ part.question_9 }}}}, "
        "Cannot attend Mass, {{ part.horoscope }}."
    )


@pytest.mark.parametrize(
    "wrong",
    [
        choice(3, 1),
        choice(3, words="Dear {{ family_name }}"),
        choice(3, kind="stars"),
        tick(3, mandatory=True),
        choice(9),
        tick(1, words="Again"),
        tick(8, words="Eleventh"),
    ],
)
def test_a_question_that_is_refused_goes_alone(wrong):
    """Named by its words; the campaign's highest number stays."""
    rows = [tick(1)]
    if wrong["words"] == "Eleventh":
        rows = [tick(number) for number in (1, 2, 3, 4, 5, 6, 7, 10, 11, 12)]
    last = 12 if len(rows) == 10 else 8
    checked = designed(*rows, wrong, last=last)
    kept = checked.setup["campaign"]["family_questions"]
    assert kept == asked(*rows, last=last)
    label = f"Question “{wrong['words']}”"
    assert said(checked.left)[label] == "This release doesn't accept it."


def test_boxes_and_questions_that_no_release_has():
    """A box that this release lacks is named; numbers past the limit end the value."""
    checked = designed(
        tick(1), last=10**7, family_boxes=boxes("cannot_give", "cannot_sing")
    )
    campaign, left = checked.setup["campaign"], said(checked.left)
    assert campaign["family_boxes"] == boxes("cannot_give")
    assert left["Boxes that are off: cannot_sing"] == "This release doesn't have it."
    assert "family_questions" not in campaign
    assert {VISIT, "Your own questions"} <= set(left)


def test_nothing_is_stored_for_boxes_that_are_as_usual():
    """The only box that was off is one that this release lacks."""
    checked = designed(tick(1), family_boxes=boxes("cannot_sing"))
    assert "family_boxes" not in checked.setup["campaign"]


def test_the_page_of_a_box_that_is_off_may_be_off():
    """As the site itself stores it."""
    kept = boxes("cannot_attend", page="own_4")
    checked = designed(tick(1), family_boxes=kept)
    assert checked.setup["campaign"]["family_boxes"] == kept
    assert BACK not in said(checked.left)
