"""Last year's starting file (#527), as its views render it.

The checked files are the writer's own example, changed as each state needs and read
by the real reader, so what a page says is what the reader says.

- ``START``: Create the campaign with its two choices first. Its upload is answered
  by a redirect to ``FOUND``, ``START-refused``'s with the choices again and the
  words at the file field (400), ``START-busy``'s with a typed refusal (503), and
  ``START-cut``'s as the proxy answers an upload that broke off (504, nothing).
  ``START-kept`` has a file that is kept already.
- ``FOUND``: a file with nothing to check. Start fresh leads to ``NONE``.
- ``FOUND-mixed``: things to check, things left out and a changed ParishSoft, with
  names that are markup (``HOSTILE``).
- ``FOUND-not-loaded``: this site has no ParishSoft data yet.
- ``FOUND-unusable``: a kept file that today's rules refuse.
- ``FOUND-reading``: a kept file while another one is being read.
- ``FOUND-many``: a file with hundreds of things to say (``MANY``).
- ``NONE``: no file is kept, so the two choices; ``NONE-waiting`` can't take one yet.
"""

import json
from datetime import UTC, datetime
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_setup_file as setup_file
from parishkit.stewardship.accounts import campaign_setup_upload as files
from parishkit.stewardship.accounts import campaign_setup_upload_views as views
from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.campaign_setup_compare import ParishSoft
from parishkit.stewardship.accounts.campaign_setup_reader import REFUSALS, read
from parishkit.stewardship.accounts.campaign_setup_upload_models import (
    CampaignSetupUpload,
)

from ..campaign_setup_example import SAMPLE
from .campaign_create_components import PAGE as CREATE
from .campaign_create_components import _form

START = "/campaign-setup-start"
FOUND = "/campaign-setup-found"
NONE = "/campaign-setup-none"
UPLOAD = reverse("admin:campaign_setup_check")
DISCARD = reverse("admin:campaign_setup_discard")
ADDRESS = reverse("admin:campaign_setup_upload")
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
    } | values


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

    def check(**values):
        """The file's own page, whose region is read again from ``NONE``."""
        html = render_to_string(
            "stewardship/campaign-setup-check.html",
            context
            | {
                "admin_chrome": chrome,
                "ready": True,
                "choose_url": f"{START}#campaign-setup-upload",
            }
            | values,
        )
        return "text/html", html.replace(
            f'data-refresh-url="{ADDRESS}"', f'data-refresh-url="{NONE}"'
        )

    def found(value, source):
        """The page of a kept file."""
        return check(
            kept=kept(),
            by=Actor("Example, Morgan", "admin@example.org", UUID(int=8)),
            look=files.look(read(packed(value)), {"palette": "green"}, source),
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
        f"{START}-kept": start(panel(kept=kept())),
        FOUND: found(clean(), SAME),
        f"{FOUND}-mixed": found(mixed(), CHANGED),
        f"{FOUND}-not-loaded": found(example(), None),
        f"{FOUND}-unusable": check(kept=kept(), refused=True),
        f"{FOUND}-reading": check(kept=kept()),
        f"{FOUND}-many": found(*many()),
        NONE: check(upload=panel()),
        f"{NONE}-waiting": check(ready=False),
    }
