"""Last year's starting file (#527), as its views render it.

The checked files are the writer's own example, changed as each state needs and read
by the real reader, so what a page says is what the reader says.

- ``START``: Create the campaign with its two choices first. Its upload is answered
  by a redirect to ``FOUND``, ``START-refused``'s with the choices again and the
  words at the file field (400), ``START-busy``'s with a typed refusal (503), and
  ``START-cut``'s as the proxy answers an upload that broke off (504, nothing).
- ``CREATE_FROM``: Create the campaign filled in from a kept file, posting to
  itself: a test answers its Review with ``FROM_REVIEW``. ``CREATE_FROM-changed`` is it
  with a changed ParishSoft, ``CREATE_FROM-refused`` with a file that this release
  refuses, and ``CREATE_FROM-reading`` while another file is read.
- ``FOUND``: a file with nothing to check. Start fresh leads to ``NONE``.
- ``FOUND-mixed``: things to check, things left out and a changed ParishSoft, with
  names that are markup (``HOSTILE``).
- ``FOUND-not-loaded``: this site has no ParishSoft data yet.
- ``FOUND-unusable``: a kept file that today's rules refuse.
- ``FOUND-reading``: a kept file while another one is being read.
- ``FOUND-many``: a file with hundreds of things to say (``MANY``).
- ``LATER``: what the kept file leaves to do once the campaign is created, to read only,
  on the wizard's Pages and emails step; ``LATER-schedules`` was opened from Dates and
  mail schedules, whose suggestions were added; ``LATER-none`` has nothing to check,
  ``LATER-reading`` waits for another file and ``LATER-unusable`` can't be read any
  more.
- ``NONE``: no file is kept, so the two choices; ``NONE-waiting`` can't take one yet.
"""

import json
from datetime import UTC, date, datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse
from PIL import Image

from parishkit.stewardship.accounts import campaign_setup_create as from_file
from parishkit.stewardship.accounts import campaign_setup_file as setup_file
from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts import campaign_setup_upload_views as views
from parishkit.stewardship.accounts import (
    campaign_wizard,
    families_choice,
    setup_help,
)
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.campaign_create_views import any_zone
from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm
from parishkit.stewardship.accounts.campaign_setup_compare import ParishSoft, compare
from parishkit.stewardship.accounts.campaign_setup_reader import REFUSALS, Line, read
from parishkit.stewardship.accounts.campaign_setup_upload_models import (
    CampaignSetupUpload,
)
from parishkit.stewardship.campaigns.active_roles import RosterRole
from parishkit.stewardship.campaigns.leader_roles import role_choices

from ..campaign_setup_example import clean, example, packed
from .campaign_create_components import PAGE as CREATE
from .campaign_create_components import _form

START = "/campaign-setup-start"
FOUND = "/campaign-setup-found"
NONE = "/campaign-setup-none"
LATER = "/campaign-setup-later"
CREATE_FROM = "/campaign-create-from-file"
FROM_REVIEW = "/campaign-create-from-file-review"
UPLOAD = reverse("admin:campaign_setup_check")
NOT_OFFERED = (
    Line(
        "Report email: Weekly report",
        ("Its part “horoscope” is left out: this release can't use it.",),
    ),
    Line(
        "Reminder that would be sent on November 20, 2054",
        ("It falls outside this campaign's dates.",),
    ),
)
DISCARD = reverse("admin:campaign_setup_discard")
ADDRESS = reverse("admin:campaign_setup_upload")
CAMPAIGN = reverse("admin:campaign_create")
# The day the filled in form is drawn on, and the new site as it is.
TODAY = date(2055, 6, 1)
LOGO = "5270c000-0000-4000-8000-0000000000aa"
PARISH = {"palette": "green", "date_format": "eu_long", "branding": {"large": LOGO}}
ROLES = [RosterRole("Leader", 12, 11), RosterRole("Past member", 5, 5)]
NAME = "stewardship-campaign-setup-2055.json"
HOSTILE = '<img src=x onerror="window.hacked = true">'
# The fixtures' limit, so a small file counts as too large.
MAX_BYTES = 2048
BUSY = "Another starting file is being checked right now."
REFUSED = str(REFUSALS["damaged"])
CUT_OFF = str(views.CUT_OFF)
LEAVES = f'data-in-place-leaves="{FOUND}"'
POSTS = {}
SAME = ParishSoft(
    ministries={7: "Choir", 12: "Greeters"},
    funds={1: "Offertory"},
    family_groups={3: "Parishioners"},
    roles=("Leader", "Past member"),
)
CHANGED = ParishSoft(
    ministries={7: "Bell ringers", 12: "Greeters", 14: "Altar servers", 15: "Lectors"},
    funds={1: "Offertory", 5: "Building fund"},
    family_groups={3: "Parishioners"},
    roles=("Leader",),
)


def mixed():
    """A file with much to say, some of it in names that are markup."""
    value = example()
    campaign = value["campaign"]
    campaign["name"] = HOSTILE
    campaign["family_questions"]["questions"][1]["words"] = HOSTILE
    campaign["ministries"].append({"number": 13, "name": HOSTILE})
    value["parish"]["palette"] = "sepia"
    value["surprise"] = 1
    for entry in value["texts"]:
        if entry["key"] == "email.confirmation":
            entry["html"] = "<p>Welcome to {{ no_such_name }}.</p>"
            entry["text"] = "Welcome to {{ no_such_name }}."
    return value


def families_source():
    """This year's Families, in last year's Family group and in another one."""
    facts = [(True, 3, "Parishioners", frozenset({"Active"}), frozenset({"Active"}))]
    groups = (
        families_choice.Group(3, "Parishioners", 40),
        families_choice.Group(8, "Staff", 2),
    )
    loaded = datetime(2055, 6, 1, 6, 5, tzinfo=UTC)
    return families_choice.Source(None, loaded, groups, tuple(facts * 40))


def filled(value, source, *, name=NAME):
    """The creation form that a file with this content fills in, and its ``Start``."""
    begun = from_file.Start(kept(name), read(packed(value)))
    setup = begun.checked.setup
    suggested = from_file.roles(setup)
    form = CampaignSettingsForm(
        initial={"timezone": "America/New_York", "base_digest": "a" * 64}
        | {"ministry_leader_roles": suggested["ministry_leader_roles"]}
        | from_file.initial(setup, source, TODAY),
        previous={},
        ministries=[(str(key), name) for key, name in source.ministries.items()],
        funds=[(str(key), name) for key, name in source.funds.items()],
        leader_choices=role_choices(["Leader"], ROLES),
        leader_roles=["Leader"],
        roster_roles=ROLES,
        suggested=suggested,
    )
    setup_help.apply(form, setup_help.ADMIN_CAMPAIGN, replace=True)
    families_choice.add_fields(form, families_source())
    from_file.add_fields(form, begun, PARISH)
    return any_zone(form, browser=False), begun


def started_from(value, source, *, name=NAME):
    """Create the campaign's context while a file with this content is kept."""
    form, begun = filled(value, source, name=name)
    return {
        "form": form,
        "families": families_choice.section_context(form),
        "begun": begun,
        "look": from_file.look_choices(form),
        "gone": files.groups(compare(form.setup, source).gone),
        "also": from_file.also(compare(form.setup, source)),
        "configuration": {"mode": "testing"},
        "page_url": CREATE_FROM,
        "errors": [],
    }


MANY = 300


def many():
    """A file with ``MANY`` Ministries that ParishSoft lacks and as many reports that
    lost their people, and the ParishSoft data that lacks them."""
    value = clean()
    value["campaign"]["ministries"] = [
        {"number": 1000 + number, "name": f"Ministry {number:03}"}
        for number in range(MANY)
    ]
    value["left_out"]["report_recipients"] = [
        {"report": f"Letter {number:03}", "count": 2} for number in range(MANY)
    ]
    return value, SAME


def kept(name=NAME):
    """The stored row without its bytes."""
    return CampaignSetupUpload(
        version=3,
        name=name,
        sha256="a" * 64,
        uploaded_by=UUID(int=8),
        uploaded_at=datetime(2055, 9, 1, 14, 5, tzinfo=UTC),
    )


def panel(**values):
    """``campaign_setup_upload_views.panel``'s context, without a database."""
    return {
        "kept": None,
        "max_bytes": MAX_BYTES,
        "name_start": setup_file.FORMAT,
        "cut_off": CUT_OFF,
        "error": "",
        "chosen": bool(values.get("error")),
        "first": views.FILE_FIRST,
    } | values


def drawn_logo(color):
    """A plain logo of this color, wide enough to see in the preview."""
    stream = BytesIO()
    Image.new("RGB", (480, 160), color).save(stream, "PNG")
    return stream.getvalue()


def review():
    """The confirmation of a campaign that starts from a file, with last year's
    colors and logos and a module that was on last year and isn't now."""
    left = [Line("Financial stewardship", ("Its page isn't in this campaign.",))]
    return render_to_string(
        "stewardship/campaign-create-review.html",
        {
            "review": {
                "made": SimpleNamespace(written=9, usual=5, left=left),
                "content": 5,
                "look": ["Colors", "Logos"],
                "left": files.groups(left),
                "families": {
                    "words": "Families registered to this parish.",
                    "matches": 40,
                    "emailable": 38,
                },
                "preview": "synthetic-signed-intent",
            }
        },
    )


def components(context, admin):
    """Every page above."""
    chrome = admin | {"campaign_wizard": campaign_wizard.creation()}

    def start(upload, action=UPLOAD):
        """Create the campaign with the two choices."""
        html = render_to_string(
            "stewardship/campaign-create.html",
            context
            | {
                "admin_chrome": chrome,
                "configuration": {"mode": "testing"},
                "form": _form(),
                "page_url": CREATE,
                "errors": [],
                "upload": upload,
            },
        )
        html = html.replace(f'data-in-place-leaves="{ADDRESS}"', LEAVES)
        return "text/html", html.replace(f'action="{UPLOAD}#', f'action="{action}#')

    def create(values):
        """Create the campaign while a file is kept."""
        return "text/html", render_to_string(
            "stewardship/campaign-create.html",
            context | {"admin_chrome": chrome} | values,
        )

    def check(**values):
        """The file's own page, whose region is read again from ``NONE``."""
        html = render_to_string(
            "stewardship/campaign-setup-check.html",
            context
            | {
                "admin_chrome": chrome,
                "ready": True,
                "upload": panel(kept=values.get("kept")),
            }
            | values,
        )
        html = html.replace(f'href="{CAMPAIGN}"', f'href="{CREATE_FROM}"')
        return "text/html", html.replace(
            f'data-refresh-url="{ADDRESS}"', f'data-refresh-url="{NONE}"'
        )

    def found(value, source):
        """The page of a kept file, which waits for ParishSoft's data."""
        return check(
            ready=source is not None,
            kept=kept(),
            by=Actor("Example, Morgan", "admin@example.org", UUID(int=8)),
            look=files.look(read(packed(value)), PARISH, source),
        )

    def later(value=None, *, step="content", **values):
        """What the file leaves to do, as a sub-page of ``step``. The list of what
        isn't suggested is Dates and mail schedules' own (``stepper_components``)."""
        wizard = campaign_wizard.build(
            True,
            step,
            done={"settings"},
            mail_test_url=CREATE,
            no_schedules=False,
            sub=True,
        )
        if value is not None:
            checked = read(packed(value))
            values = (
                {"read": True, "year": value["campaign_year"]}
                | {
                    "check": files.groups(checked.check),
                    "left": files.groups(checked.left),
                }
                | values
            )
        return "text/html", render_to_string(
            "stewardship/campaign-setup-later.html",
            context
            | {"admin_chrome": admin | {"campaign_wizard": wizard}, "kept": kept()}
            | {"again": LATER}
            | values,
        )

    refused = check(
        upload=panel(error=REFUSED),
        errors=[{"field_id": "campaign-setup-input", "message": REFUSED}],
    )
    busy = {"errors": [{"code": "unavailable", "message": ""}]} | {
        "refusal": {"message": BUSY, "fix": "Wait a few minutes, then try again."}
    }
    POSTS.update(
        {
            UPLOAD: (303, FOUND, ""),
            f"{UPLOAD}?refused": (400, None, refused[1]),
            f"{UPLOAD}?busy": (503, None, json.dumps(busy), "application/json"),
            f"{UPLOAD}?cut": (504, None, ""),
            DISCARD: (303, NONE, ""),
        }
    )
    return {
        START: start(panel()),
        f"{START}-refused": start(panel(), f"{UPLOAD}?refused"),
        f"{START}-busy": start(panel(), f"{UPLOAD}?busy"),
        f"{START}-cut": start(panel(), f"{UPLOAD}?cut"),
        CREATE_FROM: create(started_from(clean(), SAME)),
        f"{CREATE_FROM}-changed": create(started_from(mixed(), CHANGED)),
        f"{CREATE_FROM}-refused": create(
            {"begun": from_file.Start(kept(), None), "form": _form()}
        ),
        f"{CREATE_FROM}-reading": create({"reading": True}),
        FROM_REVIEW: ("text/html", review()),
        reverse("admin:campaign_setup_logo"): ("image/png", drawn_logo("#1f4e79")),
        reverse("public:branding_asset", args=[LOGO]): (
            "image/png",
            drawn_logo("#2e6b3f"),
        ),
        FOUND: found(clean(), SAME),
        f"{FOUND}-mixed": found(mixed(), CHANGED),
        f"{FOUND}-not-loaded": found(example(), None),
        f"{FOUND}-unusable": check(kept=kept(), refused=True),
        f"{FOUND}-reading": check(kept=kept()),
        f"{FOUND}-many": found(*many()),
        LATER: later(mixed(), not_offered=files.groups(NOT_OFFERED)),
        f"{LATER}-schedules": later(
            mixed(),
            step="schedules",
            not_offered=files.groups(NOT_OFFERED),
            added=True,
        ),
        f"{LATER}-none": later(clean()),
        f"{LATER}-reading": later(read=False),
        f"{LATER}-unusable": later(read=True, refused=True),
        NONE: check(upload=panel()),
        f"{NONE}-waiting": check(ready=False),
    }
