"""The worklist commands' own pieces (#1735): vocabularies and refusals.

The pages' reads, files, admissions, services and events are the pages'
own, proven against the pages and the SQL guard in
``database/test_admin_worklists_cli_postgresql.py``; these tests cover what
only the commands add. ``export limitations`` and its JSON Lines went with
#2780: the Limitations page's bulk form names each answer's
``item:version``.
"""

import io
import json
from uuid import uuid4

import pytest

from parishkit.stewardship import (
    admin_cli,
    admin_family_exports,
    admin_worklists,
)
from parishkit.stewardship.admin_followup import InvalidFollowup
from parishkit.stewardship.admin_worklists import INFORMATION, LIMITATIONS
from parishkit.stewardship.pipeline import Decision, Placement, Stage, Stream
from parishkit.stewardship.reports import information_worklist, limitations
from parishkit.stewardship.reports.information_worklist import EXPORT_FILTERS
from parishkit.stewardship.responses import information, limitation_review
from parishkit.stewardship.responses.census_review import bulk_key_for

from .admin_cli_helpers.cli import quiet  # noqa: F401


def test_the_command_line_vocabularies_are_the_pages():
    """Stage and decision choices match the pages' own."""
    assert set(admin_worklists.INFORMATION_STAGES) == information_worklist.STAGE_CHOICES
    assert set(admin_worklists.INFORMATION_STAGES) == set(EXPORT_FILTERS)
    assert (
        *(stage.value for stage in limitations.STAGES),
        "all",
    ) == admin_worklists.LIMITATION_STAGES
    for decisions in (information.DECISIONS, limitation_review.DECISIONS):
        assert set(admin_worklists.DECIDE_ACTIONS) == {
            action.value for action in decisions
        }


def test_handled_offers_back_to_review_and_history_offers_nothing():
    """Handled is undone by Back to review (#1840), and a request in
    History takes no decision."""
    placement = Placement(Stage.HANDLED, Decision.ACCEPTED)
    for stream in (Stream.ADDITIONAL_INFORMATION, Stream.CANNOT_PARTICIPATE):
        assert admin_worklists.row_actions(stream, placement, True) == [
            "back_to_review"
        ]
    history = Placement(Stage.HISTORY)
    assert (
        admin_worklists.row_actions(Stream.ADDITIONAL_INFORMATION, history, True) == []
    )


def problems(error):
    """The fields an ``InvalidFollowup`` names."""
    return [found["field"] for found in error.value.fields]


def test_choices_the_page_could_not_post_are_refused():
    """More than 100 items, a long or unbounded note, or an answer id the
    page never draws; a Limitations id is returned in its canonical form."""
    many = {uuid4(): 1 for _ in range(101)}
    with pytest.raises(InvalidFollowup) as error:
        admin_worklists.check_choice(INFORMATION, many, "")
    assert problems(error) == ["item"]
    with pytest.raises(InvalidFollowup) as error:
        admin_worklists.check_choice(INFORMATION, {uuid4(): 1}, "x" * 2001)
    assert problems(error) == ["note"]
    with pytest.raises(InvalidFollowup) as error:
        admin_worklists.check_choice(INFORMATION, {uuid4(): 1}, "nul\x00")
    assert problems(error) == ["note"]
    for item in ("m041-3", "x41", "f41-3", "p41-NOT-A-UUID", "m41"):
        with pytest.raises(InvalidFollowup) as error:
            admin_worklists.check_choice(LIMITATIONS, {item: 0}, "")
        assert problems(error) == ["item"], item
    assert admin_worklists.check_choice(LIMITATIONS, {"m41-3": 2, "f41": 0}, "ok") == {
        "m41-3": 2,
        "f41": 0,
    }


def test_each_item_s_key_is_the_service_s():
    """One item takes the key itself; several each take the key derived from
    it, as the services derive them."""
    key = uuid4()
    first, second = uuid4(), uuid4()
    assert admin_worklists._keys({first: 1}, key) == {first: key}
    assert admin_worklists._keys({first: 1, second: 2}, key) == {
        first: bulk_key_for(key, first),
        second: bulk_key_for(key, second),
    }
    assert admin_worklists._keys({"m41-3": 0, "f41": 0}, key) == {
        "m41-3": bulk_key_for(key, "m41-3"),
        "f41": bulk_key_for(key, "f41"),
    }


@pytest.mark.parametrize(
    "argv",
    [
        ["information", "decide", "--action", "edit", "--item", f"{uuid4()}:1"],
        ["information", "decide", "--action", "accept", "--item", "nine:1"],
        ["information", "decide", "--action", "accept", "--item", str(uuid4())],
        ["information", "decide", "--action", "accept"],
        ["limitations", "decide", "--action", "accept", "--item", "m41-3"],
        ["limitations", "decide", "--action", "accept", "--item", "m41-3:x"],
        ["limitations", "decide", "--action", "entered_by_hand", "--item", "f41:0"],
        ["information", "list", "--stage", "conflict"],
        ["information", "list", "--search", "Private"],
        ["export", "information", "--stage", "updated"],
    ],
)
def test_options_outside_the_pages_vocabulary_are_usage_errors(argv):
    """Only the pages' decisions and stages, and ID:VERSION items."""
    out = io.StringIO()
    code = admin_cli.main(
        [*argv, "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=out,
    )
    assert code == 2, argv
    assert json.loads(out.getvalue())["error"]["code"] == "usage"


def test_an_information_export_stage_is_the_export_pane_s_filters():
    """``export information --stage`` posts what the worklist's export pane
    posts for that Stage; with a follow-up --filter it is invalid."""
    for stage, (disposition, needed, completed) in EXPORT_FILTERS.items():
        assert admin_family_exports.stage_filters(["start=2054-10-01"], stage) == {
            "start": "2054-10-01",
            "sort": "name",
            "disposition": disposition,
            "needed": needed,
            "completed": completed,
        }
    assert admin_family_exports.stage_filters(["needed=yes"], None) == {"needed": "yes"}
    # A sort the operator chose is kept, as the pane posts the table's.
    assert admin_family_exports.stage_filters(["sort=newest"], "handled")["sort"] == (
        "newest"
    )
    for name in ("disposition", "needed", "completed"):
        with pytest.raises(ValueError):
            admin_family_exports.stage_filters([f"{name}=any"], "to_review")
