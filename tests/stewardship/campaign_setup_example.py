"""One full setup with made-up names, for next year's starting file (#527).

``document`` holds every setting that a campaign and a parish can have, each
address, person, ID and secret of it a value of ``PRIVATE``, so a test can say
that none gets into the file. ``SAMPLE`` is the file made from it, frozen: the
example of the format's specification (campaign-setup-file/spec.md).
"""

import hashlib
import json
import struct
import zlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from parishkit.stewardship.accounts import campaign_setup_file as setup_file

from .content_factory import content
from .family_pages_cases import asked, choice, tick, written
from .report_samples import report

SAMPLE = Path(__file__).parent / "fixtures" / "campaign_setup_file.json"
MADE = {"release": "1.2.3", "made_on": date(2054, 11, 3)}
ORIGIN = "https://campaign.example.org"
TOKEN = "T" * 43
# As the sanitizer writes every link.
REL = 'rel="noopener noreferrer"'


def identifier(number):
    """A record's fixed ID, no part of which is in the file."""
    return f"0000{number:04d}-aaaa-4bbb-8ccc-dddddddddddd"


CAMPAIGN = identifier(1)
# What must never leave the site, wherever the configuration holds it.
PRIVATE = {
    "parish": "Synthetic Parish of the Example",
    "website": "https://parish.example.org/",
    "phone": "+12025550123",
    "giving": "https://giving.example.org/",
    "organization": "987654321",
    "fingerprint": "f" * 64,
    "login": "administrator@login.example.org",
    "recipient": "council@report.example.org",
    "user": identifier(90),
    "talent": "A retired talent",
}


def png(shade, width=1):
    """A PNG of this grey, ``width`` pixels wide and one high."""

    def chunk(kind, data):
        """One PNG chunk with its check sum."""
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", width, 1, 8, 0, 0, 0, 0)
    pixel = zlib.compress(bytes([0] + [shade] * width), 0)
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        chunk(*part) for part in ((b"IHDR", header), (b"IDAT", pixel), (b"IEND", b""))
    )


LOGOS = {name: identifier(10 + n) for n, name in enumerate(setup_file.LOGOS)}
IMAGES = {name: identifier(20 + n) for n, name in enumerate(setup_file.ARTWORK_SLOTS)}
BYTES = {
    reference: png(shade * 20)
    for shade, reference in enumerate((*LOGOS.values(), *IMAGES.values()))
}
# A banner is at least twice as wide as it is tall.
BYTES[IMAGES["banner"]] = png(80, width=2)
FILES = {
    "guide": ("Guide to giving.pdf", "pdf", b"%PDF-1.4\n%made up\n%%EOF\n"),
    "map": ("Parish map.png", "png", png(240)),
    "unused": ("Nobody links this.pdf", "pdf", b"%PDF-1.4\n%unused\n%%EOF\n"),
}


def receipt(key, data, **values):
    """A stored picture's receipt, as its table's row has it."""
    return SimpleNamespace(
        pk=key,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        **({"width": 1, "height": 1} | values),
    )


def sources(**changes):
    """What the database adds to ``document``."""
    files = tuple(
        receipt(
            f"file-{slug}",
            data,
            slug=slug,
            original_name=name,
            kind=kind,
            token=TOKEN if slug == "map" else slug[0] * 43,
            **({} if kind == "png" else {"width": None, "height": None}),
        )
        for slug, (name, kind, data) in FILES.items()
    )
    values = {
        "ministries": {7: "Choir", 12: "Greeters"},
        "funds": {1: "Offertory", 2: None},
        "assets": {
            key: receipt(key, data, width=1 + (key == IMAGES["banner"]))
            for key, data in BYTES.items()
        },
        "files": files,
        "stored": frozenset(row.pk for row in files),
        "emails": (identifier(43), identifier(44), identifier(45)),
        "names": {
            identifier(43): "Welcome",
            identifier(44): "Please respond",
            identifier(45): "Last days",
        },
        "origin": ORIGIN,
    }
    return setup_file.Sources(**values | changes)


def read(picture):
    """The bytes of one of the example's pictures."""
    key = picture.row.pk
    return FILES[key[5:]][2] if key.startswith("file-") else BYTES[key]


def _record(number, **values):
    """A content record of the campaign with a fixed ID."""
    return content(CAMPAIGN, **values) | {"id": identifier(number)}


def document():
    """The applied configuration, with every setting that it can have."""
    campaign = {
        "name": "Synthetic stewardship",
        "year_label": "2055",
        "timezone": "America/New_York",
        "start_date": "2054-10-01",
        "end_date": "2054-10-31",
        "modules": ["census", "financial", "ministry"],
        "ministry_duids": [7, 12],
        "financial": {
            "start": "2055-01-01",
            "end": "2055-12-31",
            "comparison_start": "2054-01-01",
            "comparison_end": "2054-12-31",
            "fund_duids": [1],
            "comparison_fund_duids": [1, 2],
            "overlap_confirmed": False,
        },
        "share_options": [
            {
                "id": identifier(70),
                "label": "Online",
                "free_text": False,
                "short_label": "Web",
            },
            {"id": identifier(71), "label": "Another way", "free_text": True},
        ],
        "content_versions": {"welcome": identifier(40)},
        "additional_information": True,
        "talent_options": [
            {"id": identifier(80), "label": PRIVATE["talent"], "free_text": False}
        ],
        "artwork": {"images": dict(IMAGES), "hide_banner": ["reminder"]},
        "reminder_workgroup": "No reminders",
        "ministry_leader_roles": ["Leader"],
        "ministry_inactive_roles": ["Past member"],
        "campaign_families": {
            "rule": "advanced",
            "registered": True,
            "family_groups": [{"id": 3, "name": "Parishioners"}],
            "member_statuses": ["Active"],
        },
        "family_pages": {
            "order": ["own_2", "people", "financial", "closing", "additional"],
            "own": [{"id": 2, "title": "Our building"}],
            "last_id": 4,
        },
        "family_boxes": {"off": ["cannot_give"], "attend_page": "own_2"},
        "family_questions": asked(
            choice(3, 1, 4, last=5, page="own_2", mandatory=True),
            tick(1),
            written(6),
            last=7,
        ),
    }
    texts = [
        _record(
            40,
            html=f'<p>See the <a href="{{{{ file.guide }}}}" {REL}>guide</a> and '
            f'the <a href="{ORIGIN}/files/{TOKEN}" {REL}>map</a>.</p>',
            text="See the guide {{ file.guide }} and the map "
            f"{ORIGIN}/files/{TOKEN}.",
        ),
        _record(
            41,
            slot="own_2",
            html="<p>We began in 1950. Call 202-555-0199.</p>",
            text="We began in 1950. Call 202-555-0199.",
        ),
        _record(42, kind="email", slot="confirmation"),
        _record(43, kind="email", slot="initial"),
        _record(44, kind="email", slot="reminder"),
        _record(45, kind="email", slot="reminder", subject="Last days"),
        _record(46, slot="submission_confirmation", html="<p>Bye.</p>", text="Bye."),
    ]
    schedules = [
        ("initial", "2054-10-01", identifier(43)),
        ("reminder", "2054-10-20", identifier(45)),
        ("reminder", "2054-10-10", identifier(44)),
    ]
    reports = [
        report(
            campaign_id=CAMPAIGN,
            name="Weekly report",
            schedule={
                "type": "repeat",
                "frequency": "weekly",
                "weekdays": [0],
                "from": "campaign_start",
                "until": "campaign_end",
                "time": "07:00:00",
            },
            recipients=[
                {"group": "staff"},
                {"user": PRIVATE["user"]},
                {"address": PRIVATE["recipient"]},
            ],
            skip_dates=["2054-10-08"],
            paused_ranges=[{"start": "2054-10-20T13:00:00+00:00", "end": None}],
        ),
        report(
            campaign_id=CAMPAIGN,
            name="Council report",
            schedule={"type": "once", "date": "2054-10-15", "time": "07:00:00"},
            intro_html="<p>For the council.</p>",
            intro_text="For the council.",
            recipients=[{"address": PRIVATE["recipient"]}],
        ),
    ]
    parish = {
        "name": PRIVATE["parish"],
        "website": PRIVATE["website"],
        "timezone": "America/New_York",
        "phone": PRIVATE["phone"],
        "branding": dict(LOGOS),
        "online_giving_url": PRIVATE["giving"],
        "date_format": "iso",
        "palette": "blue",
    }
    return {
        "sections": {
            "parish": [{"id": identifier(2), "values": parish}],
            "integrations": [
                {
                    "id": identifier(3),
                    "values": {
                        "kind": "parishsoft",
                        "settings": {"organization_id": PRIVATE["organization"]},
                        "credential_fingerprint": PRIVATE["fingerprint"],
                    },
                }
            ],
            "login_rules": [
                {"id": identifier(4), "values": {"address": PRIVATE["login"]}}
            ],
            "campaigns": [{"id": CAMPAIGN, "values": campaign}],
            "content": texts,
            "schedules": [
                {
                    "id": identifier(50 + number),
                    "values": {
                        "campaign_id": CAMPAIGN,
                        "kind": kind,
                        "date": day,
                        "time": "09:00:00",
                        "weekday": None,
                        "subject": "An invitation",
                        "template_version": text,
                    },
                }
                for number, (kind, day, text) in enumerate(schedules)
            ]
            + [
                {"id": identifier(60 + number), "values": values}
                for number, values in enumerate(reports)
            ],
        }
    }


def example():
    """The writer's example, to change."""
    return json.loads(SAMPLE.read_bytes())


def packed(value):
    """A value as the bytes of a file."""
    return json.dumps(value).encode()


def clean():
    """A file in which nothing asks for a look."""
    value = example()
    campaign = value["campaign"]
    del campaign["reminder_workgroup"]
    campaign["financial"]["comparison_funds"] = [{"number": 1, "name": "Offertory"}]
    for entry in value["texts"]:
        if entry["key"] == "page.own_2":
            entry |= {"html": "<p>Come and see.</p>", "text": "Come and see."}
    value["reports"] = []
    value["left_out"] = {
        key: [] if isinstance(old, list) else 0 if type(old) is int else old
        for key, old in value["left_out"].items()
    }
    return value


def planned(changed=None, **changes):
    """The ``Setup`` of the example, or of ``changed``, with other sources."""
    return setup_file.plan(changed or document(), CAMPAIGN, sources(**changes))
