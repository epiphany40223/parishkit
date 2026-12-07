"""``campaign shares``: Share options' read.

Pure tests: the golden document, built through the projection the command
uses from stand-ins for the page's own reads; the catalog entry; and usage
errors. Parish settings, Ministries and Parish logos are read with
``pk-admin get`` (#2780); the command against a real database is in
database/test_admin_settings_cli_postgresql.py.
"""

import io
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli, admin_settings

from .admin_cli_helpers.reads import FORBIDDEN, members

CAMPAIGN = UUID("00000000-0000-4000-8000-000000000081")
OPTION = "00000000-0000-4000-8000-000000000083"
OTHER_OPTION = "00000000-0000-4000-8000-000000000084"
VERSION = "b" * 64
# The command's member names at any depth: exactly what it may print.
ALLOWED = {
    "campaign shares": {
        "version",
        "campaign_id",
        "editable",
        "short_names_editable",
        "financial",
        "options",
        "id",
        "name",
        "short_name",
        "free_text",
    },
}


def check_members(command, document):
    """The document's members are exactly the allowlist, none personal."""
    assert set(members(document)) == ALLOWED[command]
    for name in ALLOWED[command]:
        assert FORBIDDEN.search(name) is None, (command, name)


def configuration(document=None, current=None):
    """A stand-in applied configuration at ``VERSION``."""
    return SimpleNamespace(
        current_campaign_id=current,
        active_configuration=SimpleNamespace(
            digest=VERSION, canonical_document=document
        ),
    )


def test_campaign_shares_is_its_golden_projection():
    """The options in order, the label as ``name``; editable needs financial.

    A short label (#1569) is ``short_name``, empty when the option has none.
    """
    options = [
        {"id": OPTION, "label": "Prayer", "free_text": False},
        {
            "id": OTHER_OPTION,
            "label": "A gift",
            "free_text": True,
            "short_label": "Gift",
        },
    ]

    def campaign(modules):
        """A stand-in campaign with these modules and options."""
        return SimpleNamespace(
            pk=CAMPAIGN,
            active_configuration=SimpleNamespace(
                values={"modules": modules, "share_options": options}
            ),
        )

    result = admin_settings.shares_model(
        configuration(), campaign(["financial"]), True
    ).to_document()
    assert result == {
        "version": VERSION,
        "campaign_id": str(CAMPAIGN),
        "editable": True,
        "short_names_editable": True,
        "financial": True,
        "options": [
            {"id": OPTION, "name": "Prayer", "short_name": "", "free_text": False},
            {
                "id": OTHER_OPTION,
                "name": "A gift",
                "short_name": "Gift",
                "free_text": True,
            },
        ],
    }
    check_members("campaign shares", result)
    # The page edits Share options only with the financial module.
    other = admin_settings.shares_model(configuration(), campaign([]), True)
    assert not other.editable and not other.financial
    assert not other.short_names_editable
    # A live campaign: only the short labels can change (#1569).
    live = admin_settings.shares_model(
        configuration(), campaign(["financial"]), False, short_only=True
    )
    assert not live.editable and live.short_names_editable


@pytest.mark.parametrize(
    "name,model,options",
    [
        ("campaign shares", admin_settings.CampaignShares, {"--campaign"}),
    ],
)
def test_the_catalog_entries(name, model, options):
    """Any session, no state change, no event, prompt or recent sign-in."""
    entries = {entry["name"]: entry for entry in admin_cli.catalog()}
    entry = entries[name]
    assert entry["scope"] == "read_only" and not entry["changes_state"]
    assert entry["audit_event"] is None and entry["pr"] == 10
    assert not entry["prompts"] and not entry["fresh_gated"]
    names = {option["name"] for option in entry["options"]}
    assert names == {"--config", "--session-stdin"} | options
    assert entry["arguments"] == []
    assert entry["result_fields"] == list(model.field_names())


@pytest.mark.parametrize(
    "argv",
    [
        ["campaign", "shares", "--campaign", "not-a-uuid"],
    ],
)
def test_malformed_commands_are_usage_errors(argv):
    """The reads take nothing but ``campaign shares``'s ``--campaign`` UUID."""
    out = io.StringIO()
    code = admin_cli.main(
        [*argv, "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=out,
    )
    assert code == 2 and json.loads(out.getvalue())["error"]["code"] == "usage"
