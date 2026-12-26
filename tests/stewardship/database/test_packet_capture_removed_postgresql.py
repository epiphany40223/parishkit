"""The Ministry export capture without the Follow-up packet (#2399).

Migration 0217 replaces ``stewardship_ministry_export_capture_v2`` in place,
copied from 0109 with only the removed packet taken out, so under the real
web database role a ``packet`` action, or a ``ministries`` selection on any
action, is refused as invalid parameters, while one Ministry's join and leave
lists are still captured. The packet projection stays executable by web for
the leave-request contacts. The file's closing DO block passes on the
installed database and refuses 0109's body and a definer. Each catalog
change runs in a rolled-back transaction.
"""

import difflib
import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import MinistryExportSnapshot

from .task_logins import task_login
from .test_ministry_exports_postgresql import create
from .test_ministry_reports_postgresql import setup
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
TEXT = (MIGRATIONS / "0217_drop_packet_capture.sql").read_text(encoding="utf-8")
OLD = (MIGRATIONS / "0109_point_in_time_exports.sql").read_text(encoding="utf-8")
# The file's ACL record and closing self-check, run on their own.
CHECK = (
    re.search(
        r"^SELECT set_config\('stewardship\.migration_0217_acl'.*?;$", TEXT, re.M | re.S
    )[0]
    + "\n"
    + re.search(r"^DO \$check\$.*?^\$check\$;", TEXT, re.M | re.S)[0]
)
NAME = "stewardship_ministry_export_capture_v2"
# A packet as the removed form sent it: every authorized Ministry, neutral
# filters. Before 0217 an Administrator's packet was captured.
NEUTRAL = {
    "search": "",
    "activity": "any",
    "history": "current",
    "state": "any",
    "start": "",
    "end": "",
    "sort": "name",
    "zone": "",
}


def definition(text):
    """The capture's whole ``CREATE OR REPLACE FUNCTION`` statement in ``text``."""
    return re.search(
        rf"^CREATE OR REPLACE FUNCTION public\.{NAME}\(.*?^END \$\$;",
        text,
        re.M | re.S,
    )[0]


def test_the_copy_is_0109s_body_without_the_packet():
    """Only packet lines go; the rest is 0109's, operators qualified (#2166)."""

    def lines(text):
        # Unqualify the operators and drop indentation, so a line that only
        # moved out of the removed IF compares equal.
        return [
            re.sub(r"OPERATOR\(pg_catalog\.(\?[|&]?)\)", r"\1", line).strip()
            for line in definition(text).splitlines()
        ]

    diff = list(difflib.ndiff(lines(OLD), lines(TEXT)))
    added = [line[2:] for line in diff if line.startswith("+ ")]
    removed = [line[2:] for line in diff if line.startswith("- ")]
    assert added == [
        "-- The multi-Ministry Follow-up was removed (#2399): neither its action",
        "-- nor its selection of Ministries is accepted.",
        "OR NEW.parameters-ARRAY['filters','ministry','action']<>'{}'::jsonb",
        "OR request_action NOT IN ('summary','join','leave')",
        "IF (ministry_id IS NULL) IS DISTINCT FROM (request_action='summary')",
        "FROM jsonb_array_elements(NEW.document->'summaries')), '[]'::jsonb));",
    ]
    # Every other line of 0109's body is kept, in order (ndiff marks no
    # other addition). The 46 removed lines are the packet's: its two
    # variables, its parameter and selection checks, its capture, its
    # 'sections' attribution and the IF around the other capture, with the
    # lines the six additions above replace.
    assert len(removed) == 46


def snapshot(actor, configuration_id, parameters):
    """Insert a capture row directly as web, bypassing the Python checks."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), work_transaction():
        MinistryExportSnapshot.objects.create(
            campaign_id=parameters.pop("campaign_id"),
            configuration_id=configuration_id,
            actor_id=actor,
            correlation_id=uuid4(),
            parameters=parameters,
            document={},
            authorization_scope={},
        )


def test_the_capture_refuses_a_packet_and_keeps_join_and_leave(response_service):
    """A packet or a Ministry selection is invalid; lists still capture."""
    harness = setup(response_service)
    admin = user("admin@example.org").pk
    joining = create(harness, admin, ministry_id=9, action="join")
    leaving = create(harness, admin, ministry_id=4, action="leave")
    for request, duid in ((joining, 9), (leaving, 4)):
        captured = MinistryExportSnapshot.objects.get(pk=request.ministry_snapshot_id)
        assert captured.row_count == 1
        assert captured.authorization_scope["result_ministries"] == [duid]
        assert captured.document["rows"]
    for parameters in (
        {"action": "packet", "ministry": None, "ministries": None},
        {"action": "packet", "ministry": None, "ministries": [4, 9]},
        {"action": "join", "ministry": 9, "ministries": None},
    ):
        with pytest.raises(DatabaseError, match="Invalid Ministry export parameters"):
            snapshot(
                admin,
                joining.configuration_id,
                {
                    "campaign_id": harness.campaign.pk,
                    "filters": NEUTRAL,
                    **parameters,
                },
            )
    # The packet projection stays: the leave-request contacts read it.
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "SELECT has_function_privilege('public.stewardship_ministry_packet_v2"
            "(uuid,bigint[],boolean,boolean,bigint[],text,uuid)','EXECUTE')"
        )
        assert cursor.fetchone() == (True,)


@pytest.mark.usefixtures("before_0276")
def test_the_check_passes_on_the_installed_database():
    """0217's body is installed as declared."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "change",
    [
        # The body as it was before 0217, packet and all.
        definition(OLD),
        f"ALTER FUNCTION public.{NAME}() SECURITY DEFINER",
    ],
    ids=["0109-body", "definer"],
)
@pytest.mark.usefixtures("before_0276")
def test_the_check_refuses_the_body_before_it_and_a_definer(change):
    """0109's body or definer's rights cannot commit."""
    with (
        connection.cursor() as cursor,
        pytest.raises(DatabaseError, match="Migration 0217"),
        transaction.atomic(),
    ):
        cursor.execute(change)
        cursor.execute(CHECK)
