"""What is left of the worklist commands (#1735): the information Stage.

#2780 retired ``information list``, ``information decide`` and
``limitations decide`` for ``pk-admin get``/``post`` on the worklists,
whose rows' decisions are forms of their own (proven in
``database/test_admin_generic_worklists_postgresql.py``). ``report
information --stage`` and ``export information --stage`` stay until the
Administrator decides on their submitted-date filters; these tests cover
their Stage choices.
"""

import pytest

from parishkit.stewardship import admin_family_exports, admin_worklists
from parishkit.stewardship.reports import information_worklist
from parishkit.stewardship.reports.information_worklist import EXPORT_FILTERS


def test_the_information_stages_are_the_page_s():
    """The Stage choices match the page's own and its export pane's."""
    assert set(admin_worklists.INFORMATION_STAGES) == information_worklist.STAGE_CHOICES
    assert set(admin_worklists.INFORMATION_STAGES) == set(EXPORT_FILTERS)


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
