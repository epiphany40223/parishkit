"""SQL creates Family sessions only after proving a credential (#306 M3).

Web has no INSERT on the Family session table. The SECURITY DEFINER login
function re-proves the presented code MACs or link token against the stored
digests under the Family admission rules, and creates the row itself.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.db.models import F

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.credential_database import admit_grants
from parishkit.stewardship.accounts.family_authentication import _mint_session
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.sessions import FAMILY_ABSOLUTE, database_now
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    FamilySession,
    RehearsalEpoch,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import runtime_functions, runtime_grants

from .auth_builders import unguarded
from .response_builders import login
from .role_grants import web_login
from .test_family_auth_postgresql import family_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def fresh_key():
    """A new live Django session, as the sign-in saves before minting."""
    store = SessionStore()
    store.save()
    return store.session_key


def mint(**credential):
    """Call the login function in its own transaction; return the row id."""
    family = credential.pop("family")
    with transaction.atomic():
        return _mint_session(fresh_key(), family, **credential)


def test_web_cannot_insert_a_family_session_directly(family_service):  # noqa: F811
    """Only the definer function writes the table; web's INSERT is gone."""
    family = FamilyCampaign.objects.get().pk
    tables, _ = runtime_grants(ServiceRole.WEB)
    assert "INSERT" not in tables["stewardship_family_session"]
    with web_login():
        key = fresh_key()
        with (
            pytest.raises(ProgrammingError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO stewardship_family_session(id,correlation_id,version,"
                "mode,authenticated_at,last_activity_at,expires_at,family_id,"
                "session_id,rehearsal_epoch_id,credential_epoch,presence_section) "
                "SELECT %s,%s,1,'testing',now(),now(),now()+interval '1 hour',"
                "%s,%s,k.rehearsal_epoch_id,d.family_link_epoch,'' "
                "FROM stewardship_campaign_credentials k "
                "CROSS JOIN stewardship_credential_deployment d",
                [uuid4(), uuid4(), family, key],
            )
    assert not FamilySession.objects.exists()


def test_login_function_requires_a_matching_credential(family_service):  # noqa: F811
    """Wrong, foreign or malformed credentials mint nothing; valid ones do."""
    family = FamilyCampaign.objects.get().pk
    # Another Family's id: an eligible one when the fixture has one.
    other = (
        FamilyCampaign.objects.exclude(pk=family).values_list("pk", flat=True).first()
        or uuid4()
    )
    digests = family_service.rings.mac.lookups(
        family_service.campaign.pk, family_service.code
    )
    epoch = RehearsalEpoch.objects.get()
    token = family_service.token
    forged = ("A" if token[0] != "A" else "B") + token[1:]
    with web_login():
        refused = [
            dict(family=family, digests={key: "0" * 64 for key in digests}),
            dict(family=other, digests=digests),
            dict(family=family, digests={}),
            dict(family=family, token=forged),
            dict(family=other, token=token),
            dict(family=family, token="test." + token),
            dict(family=family, token="not a token"),
            dict(family=family, digests=digests, token=token),
            dict(family=family),
        ]
        for values in refused:
            assert mint(**values) is None, values
        assert not FamilySession.objects.exists()
        by_code = mint(family=family, digests=digests)
        by_link = mint(family=family, token=token)
    assert by_code is not None and by_link is not None and by_code != by_link
    rows = FamilySession.objects.filter(pk__in=[by_code, by_link])
    assert {row.family_id for row in rows} == {family}
    assert {row.mode for row in rows} == {"testing"}
    assert all(row.rehearsal_epoch_id == epoch.pk for row in rows)
    assert all(row.expires_at - row.authenticated_at == FAMILY_ABSOLUTE for row in rows)


def test_login_function_rechecks_admission_and_session_binding(
    family_service,  # noqa: F811
):
    """A dead or Admin session key, or a dirty population, refuse in SQL too."""
    family = FamilyCampaign.objects.get().pk
    token = family_service.token
    with transaction.atomic():
        assert _mint_session("x" * 32, family, token=token) is None
    # A Django session that already carries Admin session metadata.
    admin_key = fresh_key()
    now = database_now()
    with unguarded():
        PortalSession.objects.create(
            session_id=admin_key,
            principal_id=uuid4(),
            authenticated_at=now,
            last_activity_at=now,
            expires_at=now + timedelta(hours=1),
        )
    with transaction.atomic():
        assert _mint_session(admin_key, family, token=token) is None
    CampaignCredentialState.objects.update(
        population_dirty=True, version=F("version") + 1
    )
    assert mint(family=family, token=token) is None
    assert not FamilySession.objects.exists()


def test_a_sql_refusal_is_the_uniform_denial(family_service, monkeypatch):  # noqa: F811
    """If SQL refuses after Python admitted, the whole sign-in rolls back."""
    from django.contrib.sessions.models import Session

    from parishkit.stewardship.accounts import family_authentication
    from parishkit.stewardship.audit.models import AuditEvent

    client, response = login(family_service.code)
    assert response.status_code == 302
    before = client.cookies["pk_family"].value
    sessions = Session.objects.count()
    monkeypatch.setattr(family_authentication, "_mint_session", lambda *a, **k: None)
    assert client.get("/access/" + family_service.token).status_code == 403
    _, response = login(family_service.code, client)
    assert response.status_code == 403
    assert Session.objects.count() == sessions
    assert FamilySession.objects.count() == 1
    assert AuditEvent.objects.filter(event_type="family_login").count() == 1
    # The browser keeps the session it had.
    assert client.cookies["pk_family"].value == before
    assert client.get("/family/").status_code == 200


def test_web_admission_requires_exactly_the_login_function(family_service):  # noqa: F811
    """Startup admission demands web's EXECUTE and refuses any other definer."""
    functions = runtime_functions(ServiceRole.WEB)
    # The worker's definer routines are the automation maintenance task's
    # session purge (ADM-11), the export recovery's read-guard count (#386)
    # a principal's role-derived Ministry scope (#922) and the count-only
    # record of Ministry leader pairs a promotion changed (#1034), plus the
    # campaign comparison's aggregates for the daily digest's "Compared
    # with past campaigns" section (#1018), and whether the debug-off switch
    # is set (#530); it never holds the Family login function.
    assert runtime_functions(ServiceRole.WORKER) == {
        # The failed Family submits that are still a problem (0248, #3317).
        "stewardship_current_submit_failures_v1(integer)",
        "stewardship_admin_session_purge_v1(uuid[])",
        # The same task's Family and anonymous session purges (0199, #2362).
        "stewardship_family_session_purge_v1(uuid[])",
        "stewardship_anonymous_session_purge_v1(integer)",
        "stewardship_read_guard_kills_v1(uuid)",
        "stewardship_task_event_prune_v1(integer, integer, integer)",
        "stewardship_ministry_leader_scope_v1(uuid)",
        "stewardship_ministry_leader_changes_v1"
        "(uuid, uuid, uuid, uuid, uuid, uuid, uuid)",
        "stewardship_campaign_comparison_v1(uuid, date, numeric[], uuid)",
        "stewardship_campaign_archive_renewal_v1(uuid, uuid, integer)",
        # The archive's parts of each live answer, for the campaign archive
        # workbook (#1018 part (a)).
        "stewardship_campaign_archive_answers_v1(uuid, timestamp with time zone)",
        # Its answers to the parish's own questions (0280, #1063).
        "stewardship_campaign_archive_questions_v1(uuid, timestamp with time zone)",
        # Analyze a staged snapshot before the ready transition (0086, #895).
        "stewardship_source_snapshot_analyze_v1(uuid)",
        # Analyze the Family campaign tables after a first load (0172, #1932).
        "stewardship_family_campaign_analyze_v1(uuid)",
        # The publication plans' audit answer (0087, #528).
        "stewardship_publication_audited_v1(text, uuid, uuid, jsonb)",
        "stewardship_debug_logging_off_v1()",
        # The pledges a refresh re-evaluates (0135, #1747).
        "stewardship_pledge_refresh_items_v2(uuid, uuid, uuid)",
        # The added Members a promotion may link (0141, #1670).
        "stewardship_added_member_candidates_v1(uuid, uuid)",
        # The fact generations' pledge Edits and review watermark (0184,
        # 0185, #2202).
        "stewardship_pledge_edits_in_force_v1(uuid)",
        "stewardship_pledge_review_watermark_v1(uuid)",
        "stewardship_fact_pledge_edits_v1(uuid)",
        # Their scoped twins, for a Testing report email's figures (0239,
        # #3173).
        "stewardship_pledge_edits_in_force_v2(uuid, text, uuid)",
        "stewardship_fact_pledge_edits_v2(uuid, text, uuid)",
        # Queue the pending off-site backup check when setup completes
        # (0186, #2200).
        "stewardship_setup_backup_check_v1()",
        # The Testing draft's Family links, made as a refresh promotes (0212,
        # #205).
        "stewardship_draft_links_v1"
        "(uuid, text, text, uuid[], uuid[], text[], text[], uuid)",
        # A Testing report email's open requests (0236, #3151).
        "stewardship_report_email_requests_v3"
        "(uuid, uuid, timestamp with time zone, uuid)",
    }
    tables, columns = runtime_grants(ServiceRole.WEB)
    allowed = {table: set(grants) for table, grants in tables.items()}
    for table, grants in columns.items():
        allowed.setdefault(table, set()).update(grants)
    with web_login():
        admit_grants(allowed, functions=functions)
        with pytest.raises(ConfigError, match="excessive"):
            admit_grants(allowed)
    with connection.cursor() as cursor:
        cursor.execute("CREATE ROLE pk_family_login_probe LOGIN NOINHERIT")
        cursor.execute("SET SESSION AUTHORIZATION pk_family_login_probe")
    try:
        with pytest.raises(ConfigError, match="missing"):
            admit_grants({}, functions=functions)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute("DROP ROLE pk_family_login_probe")


def test_family_activity_cannot_be_recorded_in_the_future(family_service):  # noqa: F811
    """Idle renewal stops at the statement clock, as for Admin sessions."""
    assert login(family_service.code)[1].status_code == 302
    row = FamilySession.objects.get()
    with pytest.raises(IntegrityError, match="future"), transaction.atomic():
        FamilySession.objects.filter(pk=row.pk).update(
            last_activity_at=database_now() + timedelta(minutes=30),
            version=F("version") + 1,
        )


def test_an_already_bound_session_key_is_refused(family_service):  # noqa: F811
    """A Django session that already has a Family session gets no second row."""
    family = FamilyCampaign.objects.get().pk
    key = fresh_key()
    with transaction.atomic():
        assert _mint_session(key, family, token=family_service.token) is not None
    with transaction.atomic():
        assert _mint_session(key, family, token=family_service.token) is None
    assert FamilySession.objects.count() == 1
