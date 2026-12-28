"""Frozen migration 0271 removes the latest-data export (#3902).

Each upgrade test puts the schema back as it was before the file
(``before_0271``), stores rows as an older release left them, and runs the
whole file: an unfinished export refuses it, and otherwise the export's own
records go while ordinary exports, their pins and the report emails' guards
stay as they were. The file's closing check must also refuse each older body
and each missing guard.
"""

import json
import re
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.reports.export_models import (
    ExportDiscard,
    ExportPublication,
    ExportRequest,
)
from parishkit.stewardship.reports.models import CampaignFactPin
from parishkit.stewardship.source.snapshot_models import SourceSnapshotPin

from .auth_builders import unguarded
from .before_drop_exact_exports import MIGRATIONS, REPLACED, before_0271, last_body
from .task_logins import task_login
from .test_export_jobs_postgresql import (  # noqa: F401
    request_export,
    run_export,
    scenario,
)

pytestmark = pytest.mark.django_db(transaction=True)

TEXT = (MIGRATIONS / "0271_drop_exact_exports.sql").read_text(encoding="utf-8")
# Newer files that replace a function of 0271 again: 0290 (#4074), the task types'
# creators. They run after it, so that a test leaves the installed schema.
NEWER = [
    (MIGRATIONS / name).read_text(encoding="utf-8")
    for name in ("0290_boundary_retry.sql",)
]
SAVED = "".join(re.findall(r"^SELECT set_config\(.*?, true\);\n", TEXT, re.M | re.S))
CHECK = re.search(r"^DO \$check\$.*?^\$check\$;", TEXT, re.M | re.S)[0]
TABLES = [f"stewardship_exact_export_{n}" for n in ("resolution", "cancel", "request")]


def run(sql, params=None):
    """Execute as the schema owner."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def upgrade():
    """Run the whole frozen file in one transaction, as its migration does."""
    with transaction.atomic():
        run(TEXT)


def tables():
    """Which of the export's tables exist."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_class WHERE relkind='r' AND relname=ANY(%s)",
            [TABLES],
        )
        return cursor.fetchone()[0]


@contextmanager
def older_release():
    """The schema before 0271; afterwards whatever is left of it is upgraded,
    without the rows the test stored."""
    with transaction.atomic(), connection.cursor() as cursor:
        before_0271(cursor)
    try:
        yield
    finally:
        if tables():
            with unguarded():
                run("DELETE FROM stewardship_export_discard WHERE request_id IS NULL")
                for table in TABLES:
                    run(f"DELETE FROM {table}")
            upgrade()
        for text in NEWER:
            with transaction.atomic():
                run(text)


def task(like, **changes):
    """A stored task run: ``like``'s row with other values. Returns its id."""
    identifier = uuid4()
    values = {
        "id": identifier,
        "root_id": identifier,
        "task_type": "report_exact_export",
        "idempotency_key": None,
        **changes,
    }
    with unguarded():
        run(
            "INSERT INTO stewardship_task_run SELECT (jsonb_populate_record(t, "
            "%s::jsonb)).* FROM stewardship_task_run t WHERE t.id=%s",
            [json.dumps(values, default=str), like.task_id],
        )
    return identifier


def stored(facts, task_id):
    """A stored latest-data request of ``facts``'s inputs, with its source
    pin, as the older release's guards admitted it. Returns its id."""
    identifier = uuid4()
    with unguarded():
        run(
            "INSERT INTO stewardship_exact_export_request(id,correlation_id,"
            "campaign_id,requester_id,request_key,task_id,configuration_id,"
            "population_scope,source_id,submission_watermark,review_watermark,"
            "timezone_configuration_id,through_date,format,browser_timezone) "
            "SELECT %s,gen_random_uuid(),f.campaign_id,gen_random_uuid(),"
            "gen_random_uuid(),%s,gen_random_uuid(),f.population_scope,"
            "f.source_id,f.submission_watermark,f.review_watermark,"
            "f.timezone_configuration_id,f.through_date,'csv','UTC' "
            "FROM stewardship_daily_fact_set f WHERE f.id=%s",
            [identifier, task_id, facts.pk],
        )
        run(
            "INSERT INTO stewardship_source_pin(id,correlation_id,version,"
            "parent_kind,parent_id,snapshot_id) SELECT gen_random_uuid(),"
            "gen_random_uuid(),1,'report',%s,f.source_id "
            "FROM stewardship_daily_fact_set f WHERE f.id=%s",
            [identifier, facts.pk],
        )
    return identifier


def cancelled(request_id):
    """Store the request's cancellation."""
    with unguarded():
        run(
            "INSERT INTO stewardship_exact_export_cancel(id,correlation_id,"
            "request_id) VALUES (gen_random_uuid(),gen_random_uuid(),%s)",
            [request_id],
        )


def in_minutes(minutes):
    """The database's time in ``minutes``, which only a transaction may ask."""
    with transaction.atomic():
        return (database_now() + timedelta(minutes=minutes)).isoformat()


def failed(minutes):
    """The values of a run that failed ``minutes`` ago."""
    return {"state": "failed", "updated_at": in_minutes(-minutes)}


def running():
    """The values of a run a worker holds."""
    moment = in_minutes(5)
    return {
        "state": "running",
        "worker_id": uuid4(),
        "attempt": 1,
        "fence": 1,
        "heartbeat_at": moment,
        "lease_expires_at": moment,
    }


@pytest.mark.parametrize(
    "state", ["queued", "running", "retry_wait", "abandoned", "failed"]
)
def test_an_unfinished_export_refuses_the_upgrade(scenario, state):  # noqa: F811
    """Work a worker could still take up, or a failure still inside the
    longest Retry window, stops the file before it changes anything, and the
    message says what to do: after a failure, only wait."""
    ordinary = request_export(scenario)
    values = {"running": running, "failed": lambda: failed(239)}.get(
        state, lambda: {"state": state}
    )()
    with older_release():
        stored(scenario[2], task(ordinary, **values))
        with pytest.raises(DatabaseError, match="Migration 0271: 1 latest-data") as no:
            upgrade()
        advice = "run the upgrade again" if state == "failed" else "Restore the"
        assert advice in str(no.value)
        assert tables() == 3
        assert SourceSnapshotPin.objects.filter(parent_kind="report").count() == 1
    assert tables() == 0


def test_a_retry_that_ended_well_or_a_cancelled_failure_does_not_refuse(
    scenario,  # noqa: F811
):
    """Only the latest run of a chain counts, and a cancelled export cannot
    be retried."""
    ordinary = request_export(scenario)
    with older_release():
        root = task(ordinary, **failed(5))
        task(
            ordinary,
            root_id=root,
            parent_id=root,
            retry_sequence=1,
            retry_command_id=uuid4(),
            state="succeeded",
        )
        stored(scenario[2], root)
        cancelled(stored(scenario[2], task(ordinary, **failed(5))))
        upgrade()
        assert tables() == 0


def test_the_upgrade_removes_only_the_latest_data_exports_records(
    scenario,  # noqa: F811
):
    """Ended exports go with their pins and discards. The ordinary export one
    handed over to stays, with its pin, and still renders; ordinary discards,
    other source pins and the old task rows stay."""
    ordinary = request_export(scenario)
    ended = request_export(scenario)
    facts = scenario[2]
    with older_release():
        old = task(ordinary, **failed(241))
        discarded = stored(facts, old)
        handed = stored(facts, task(ordinary, state="succeeded"))
        with unguarded():
            run(
                "INSERT INTO stewardship_exact_export_resolution(id,correlation_id,"
                "request_id,export_id,fact_set_id,run_id,fence,worker_id) "
                "SELECT gen_random_uuid(),gen_random_uuid(),r.id,%s,%s,r.task_id,1,"
                "gen_random_uuid() FROM stewardship_exact_export_request r "
                "WHERE r.id=%s",
                [ordinary.pk, facts.pk, handed],
            )
            for column, value in (
                ("exact_request_id", discarded),
                ("request_id", ended.pk),
            ):
                run(
                    "INSERT INTO stewardship_export_discard(id,correlation_id,"
                    f"documents,pins,by_deploy,{column}) VALUES "
                    "(gen_random_uuid(),gen_random_uuid(),0,1,false,%s)",
                    [value],
                )
        kept = set(
            SourceSnapshotPin.objects.exclude(parent_kind="report").values_list("pk")
        )
        assert SourceSnapshotPin.objects.filter(parent_kind="report").count() == 2
        upgrade()
        assert tables() == 0
    assert set(SourceSnapshotPin.objects.values_list("pk")) == kept
    assert ExportDiscard.objects.get().request_id == ended.pk
    assert ExportRequest.objects.count() == 2
    assert CampaignFactPin.objects.filter(
        parent_kind="export", parent_id=ordinary.pk
    ).exists()
    assert TaskRun.objects.get(pk=old).task_type == "report_exact_export"
    assert run_export(scenario, ordinary)
    assert TaskRun.objects.get(pk=ordinary.task_id).state == "succeeded"
    assert ExportPublication.objects.filter(attempt__request=ordinary).exists()


def test_the_worker_can_no_longer_make_or_pin_an_export(scenario):  # noqa: F811
    """The worker made one export request, the handed-over one: now it can
    insert none and pin no facts for one, whatever its grants."""
    export = request_export(scenario)
    with task_login(ServiceRole.WORKER), connection.cursor() as cursor:
        with (
            pytest.raises(DatabaseError, match="permission denied"),
            transaction.atomic(),
        ):
            cursor.execute(
                "INSERT INTO stewardship_export_request(id) VALUES (gen_random_uuid())"
            )
        with (
            pytest.raises(DatabaseError, match="limited to report emails"),
            transaction.atomic(),
        ):
            CampaignFactPin.objects.create(
                correlation_id=uuid4(),
                fact_set_id=export.fact_set_id,
                parent_kind="export",
                parent_id=uuid4(),
            )


BROKEN = {
    **{name: last_body(file, name) for name, file in REPLACED.items()},
    "table": "CREATE TABLE stewardship_exact_export_cancel(id uuid)",
    "column": "ALTER TABLE stewardship_export_discard ADD COLUMN exact_request_id uuid",
    "nullable": (
        "ALTER TABLE stewardship_export_discard ALTER COLUMN request_id DROP NOT NULL"
    ),
    "leftover": (
        "CREATE FUNCTION public.stewardship_exact_priority_v1() RETURNS boolean "
        "LANGUAGE sql AS 'SELECT true'"
    ),
    "source trigger": (
        "ALTER TABLE stewardship_source_pin DISABLE TRIGGER source_pin_guard"
    ),
    "fact trigger": "DROP TRIGGER exact_fact_pin_insert ON stewardship_fact_pin",
    "discard trigger": (
        "ALTER TABLE stewardship_export_discard DISABLE TRIGGER export_immutable"
    ),
    "invoker": (
        "ALTER FUNCTION stewardship_export_discard_due_v1(integer) SECURITY INVOKER"
    ),
    "public": (
        "GRANT EXECUTE ON FUNCTION stewardship_export_discard_due_v1(integer) TO PUBLIC"
    ),
    "settings": (
        "ALTER FUNCTION stewardship_fact_runtime_binding_v1() RESET search_path"
    ),
    "definer": "ALTER FUNCTION stewardship_source_pin_guard() SECURITY DEFINER",
}


@pytest.mark.parametrize("broken", BROKEN)
def test_the_closing_check_refuses_an_incomplete_install(broken):
    """The file's closing check passes on the installed schema and refuses
    each replaced function's older body, each leftover and each lost guard."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(SAVED)
        cursor.execute(CHECK)
        cursor.execute(BROKEN[broken])
        with (
            pytest.raises(DatabaseError, match="Migration 0271"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)


def test_the_closing_check_refuses_the_workers_old_insert():
    """A worker that kept its INSERT of an export request is refused."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE "
            "rolname='pk_stewardship_worker') THEN CREATE ROLE pk_stewardship_worker; "
            "END IF; END $$"
        )
        cursor.execute(SAVED)
        cursor.execute(CHECK)
        cursor.execute(
            "GRANT INSERT ON stewardship_export_request TO pk_stewardship_worker"
        )
        with (
            pytest.raises(DatabaseError, match="still create an export"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
