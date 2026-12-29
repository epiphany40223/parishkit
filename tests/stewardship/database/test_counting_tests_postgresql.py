"""Which test emails count for going live: one table, asked of Python and SQL (#4168).

The pages, Home and Check ask ``campaign_mail``; Start go-live is guarded once more by
``stewardship_go_live_admin_v1`` (migration 0296). Every state that a sample test or a
real Family's test can be in is one line of ``CASES``, and both must answer it alike.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import resolve

from parishkit.stewardship.accounts import campaign_mail, campaign_mail_views
from parishkit.stewardship.accounts.campaign_family_test import recent_tickets
from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.configuration_models import (
    AppliedConfigurationVersion,
)
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from .earlier_guards import FILES, definition_before
from .role_grants import web_login
from .test_family_mail_test_postgresql import (  # noqa: F401
    deliver,
    family_test,
    prepare_tests,
    request_tickets,
)
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)

GUARD = "stewardship_go_live_admin_v1"
SAMPLE = "stewardship_campaign_mail_test"
TICKET = "stewardship_family_mail_test"
MESSAGE = "stewardship_outbox_message"
CANCELLED = (
    "stewardship_production_request",
    "stewardship_production_confirmation",
    "stewardship_production_withdrawal",
)

# What a case changes. "old" is an earlier configuration, "unsent" an email that no
# schedule sends, "key" another Google Workspace key, "campaign" another campaign (of
# the test, or of its email alone), "epoch" an earlier rehearsal's; "cancel" is a
# Cancel go-live, so many seconds after both tests were made. ``None`` is no such test
# at all.
OLD, UNSENT, KEY = {"configuration": "old"}, {"template": "unsent"}, {"key": "other"}
DONE = {"ticket": "prepared", "message": "delivered"}


def sample(state, **changes):
    """A sample test in ``state``."""
    return {"sample": {"state": state} | changes, "family": None}


def family(ticket="prepared", message="delivered", **changes):
    """A real Family's test: its ticket's state and its email's."""
    return {"sample": None, "family": {"ticket": ticket, "message": message} | changes}


CASES = {
    "no test": ({"sample": None, "family": None}, "never"),
    "sample accepted": (sample("accepted"), "counts"),
    **{
        f"sample {state}": (sample(state), "never")
        for state in (
            "queued",
            "submitting",
            "not_sent",
            "delivery_unknown",
            "cancelled",
        )
    },
    "sample of an unscheduled email": (sample("accepted", **UNSENT), "never"),
    "sample with another key": (sample("accepted", **KEY), "never"),
    "sample before a change": (sample("accepted", **OLD), "changed"),
    "sample before a cancel": (sample("accepted") | {"cancel": 1}, "never"),
    "sample as the cancel": (sample("accepted") | {"cancel": 0}, "never"),
    "sample after a cancel": (sample("accepted") | {"cancel": -1}, "counts"),
    "Family delivered": (family(), "counts"),
    **{
        f"Family email {state}": (family(message=state), "never")
        for state in (
            "pending",
            "submitting",
            "retry_wait",
            "delivery_unknown",
            "permanent_failure",
            "cancelled",
        )
    },
    # Stop go-live's cleanup deletes the email and keeps the ticket.
    "Family email deleted": (family(message=None), "never"),
    **{
        f"Family ticket {state}": (family(ticket=state, message=None), "never")
        for state in ("queued", "cancelled", "failed")
    },
    "Family, an unscheduled email": (family(**UNSENT), "never"),
    "Family before a change": (family(**OLD), "changed"),
    "Family unsure, before a change": (
        family(message="delivery_unknown", **OLD),
        "never",
    ),
    "Family before a cancel": (family() | {"cancel": 1}, "never"),
    "Family as the cancel": (family() | {"cancel": 0}, "never"),
    "Family after a cancel": (family() | {"cancel": -1}, "counts"),
    "Family of another campaign": (family(campaign="other"), "never"),
    "Family, its email of another campaign": (family(email="other"), "never"),
    # An earlier rehearsal's email counts for as long as it is there, as a sample does.
    "Family, an earlier rehearsal": (family(epoch="other"), "counts"),
    "sample of another campaign": (sample("accepted", campaign="other"), "never"),
    "Family live email": (family(mode="production"), "never"),
    "Family scheduled email": (family(purpose="initial"), "never"),
    "Family, the sample before a change": (
        {"sample": {"state": "accepted"} | OLD, "family": DONE},
        "counts",
    ),
    "sample, the Family before a change": (
        {"sample": {"state": "accepted"}, "family": DONE | OLD},
        "counts",
    ),
    "both before a change": (
        {"sample": {"state": "accepted"} | OLD, "family": DONE | OLD},
        "changed",
    ),
}

# Why an accepted test does not count, as its line on the page says (#4186): a
# change, a Cancel go-live with nothing changed, or an email no schedule sends.
WHY = {
    "sample before a change": {"changed"},
    "Family before a change": {"changed"},
    "sample before a cancel": {"cancelled"},
    "Family before a cancel": {"cancelled"},
    "sample of an unscheduled email": {"other"},
    "Family, an unscheduled email": {"other"},
}


def bare(cursor, *tables):
    """Drop every check and reference of ``tables``, and let their columns be empty.

    A case is one state among many, not the whole life that leads to it. The caller
    rolls all of it back.
    """
    assert connection.in_atomic_block, "the caller rolls this back"
    for table in tables:
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid=%s::regclass"
            " AND contype IN ('c','f')",
            [table],
        )
        for (name,) in cursor.fetchall():
            cursor.execute(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"')
        cursor.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass"
            " AND attnum>0 AND attnotnull AND NOT attisdropped AND attname<>'id'",
            [table],
        )
        for (name,) in cursor.fetchall():
            cursor.execute(f'ALTER TABLE {table} ALTER COLUMN "{name}" DROP NOT NULL')


def put(cursor, table, row, **values):
    """Write ``values`` into the row ``row`` of ``table``."""
    for column, value in values.items():
        cursor.execute(f"UPDATE {table} SET {column}=%s WHERE id=%s", [value, row])


def arrange(cursor, rows, case):
    """Make the tests of ``rows`` what ``case`` says, past every guard."""
    changed = {
        "configuration": ("configuration_id", {"old": rows["old"]}),
        "template": ("template_id", {"unsent": rows["unsent"]}),
        "key": ("fingerprint", {"other": "0" * 64}),
        "campaign": ("campaign_id", {"other": uuid4()}),
        "epoch": ("rehearsal_epoch_id", {"other": uuid4()}),
    }

    def common(table, row, facts):
        """The changes both kinds of test can have."""
        for name, (column, values) in changed.items():
            if name in facts:
                put(cursor, table, row, **{column: values[facts[name]]})
        put(cursor, table, row, created_at=rows["made"])

    if case["sample"] is None:
        cursor.execute(f"DELETE FROM {SAMPLE} WHERE id=%s", [rows["sample"]])
    else:
        put(cursor, SAMPLE, rows["sample"], state=case["sample"]["state"])
        common(SAMPLE, rows["sample"], case["sample"])
    facts = case["family"]
    if facts is None:
        cursor.execute(f"DELETE FROM {TICKET} WHERE id=%s", [rows["ticket"]])
    else:
        put(cursor, TICKET, rows["ticket"], state=facts["ticket"])
        if facts["ticket"] != "prepared":
            put(cursor, TICKET, rows["ticket"], outbox_id=None)
        common(TICKET, rows["ticket"], facts)
        if facts["message"] is None:
            cursor.execute(f"DELETE FROM {MESSAGE} WHERE id=%s", [rows["message"]])
        else:
            put(cursor, MESSAGE, rows["message"], state=facts["message"])
            if "email" in facts:
                put(cursor, MESSAGE, rows["message"], campaign_id=uuid4())
            if "epoch" in facts:
                put(cursor, MESSAGE, rows["message"], rehearsal_epoch_id=uuid4())
            for column in ("mode", "purpose"):
                if column in facts:
                    put(cursor, MESSAGE, rows["message"], **{column: facts[column]})
    if "cancel" in case:
        chain = [uuid4() for _ in CANCELLED]
        for table, row in zip(CANCELLED, chain, strict=True):
            cursor.execute(f"INSERT INTO {table}(id) VALUES (%s)", [row])
        put(cursor, CANCELLED[0], chain[0], campaign_id=rows["campaign"])
        put(cursor, CANCELLED[1], chain[1], request_id=chain[0])
        put(
            cursor,
            CANCELLED[2],
            chain[2],
            confirmation_id=chain[1],
            created_at=rows["made"] + timedelta(seconds=case["cancel"]),
        )


def guard_admits(cursor, rows):
    """Whether SQL takes a Start go-live now, asked as the web login.

    The row names only what the guard reads, so past it the next trigger refuses
    the insert, by name; nothing else may answer.
    """
    login = PortalSession.objects.get(revoked_at__isnull=True)
    cursor.execute('SET LOCAL SESSION AUTHORIZATION "pk_stewardship_web"')
    cursor.execute("SELECT pg_advisory_xact_lock(736220, 1)")
    with pytest.raises(DatabaseError) as refused, transaction.atomic():
        cursor.execute(
            "INSERT INTO stewardship_production_request(id,campaign_id,"
            "configuration_id,actor_id,initiated_by_id,reauthenticated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s)",
            [
                uuid4(),
                rows["campaign"],
                rows["configuration"],
                login.principal_id,
                login.principal_id,
                login.authenticated_at,
            ],
        )
    words = str(refused.value)
    if "current Family-test evidence" in words:
        return False
    assert "function stewardship_production_state_v1()" in words, words
    return True


@pytest.fixture
def both_tests(family_test, monkeypatch):
    """One sample and one delivered real Family's test, of the invitation.

    Returns the ids the cases change. The page offers a Testing draft no sample
    (#4168), so its send is asked for as a paused live campaign's page asks.
    """
    harness, browser, path, page = family_test
    monkeypatch.setattr(campaign_mail_views, "_in_testing", lambda service: False)
    with web_login():
        form = browser.get(page).context["form"]
        token = form["preview_token"].value()
        assert post(browser, page, {"preview_token": token}).status_code == 302
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    deliver(harness, message)
    active = SystemConfiguration.objects.get().active_configuration_id
    ticket = FamilyMailTest.objects.get()
    return {
        "campaign": harness.campaign.pk,
        "record": resolve(page).kwargs["revision_id"],
        "configuration": active,
        "old": AppliedConfigurationVersion.objects.exclude(pk=active).first().pk,
        "sample": CampaignMailTest.objects.get().pk,
        "ticket": ticket.pk,
        "message": message.pk,
        "made": ticket.created_at,
    }


def unsent_email(rows):
    """Another email of the same configuration that no schedule names."""
    row = ContentVersion.objects.get(
        record_id=rows["record"], configuration_id=rows["configuration"]
    )
    row.pk, row.record_id, row._state.adding = uuid4(), uuid4(), True
    row.save(force_insert=True)
    return row.pk


def answers(rows):
    """The standing and why each listed test does not count, as the pages read them."""
    version = AppliedConfigurationVersion.objects.get(pk=rows["configuration"])
    campaign = rows["campaign"]
    templates = campaign_mail.family_templates(version.canonical_document, campaign)
    listed = campaign_mail.recent_tests(
        campaign, CampaignMailTest(configuration=version), templates
    )["items"] + recent_tickets(campaign, version)
    marked = {item["id"] for item in listed if item["counts"]}
    for item in listed:
        # Only a test that was accepted says why it doesn't count.
        assert not (item["counts"] and item["why"])
    named = campaign_mail.counting_test_id(version, campaign)
    standing = campaign_mail.mail_test_standing(version, campaign)
    assert (named in marked) is bool(marked) is (standing == "counts")
    # The pages' badge names the email of the test that counts.
    tested = campaign_mail.counting_email(version, campaign)
    assert (None if tested is None else str(tested)) == (
        "invitation" if marked else None
    )
    return standing, {item["why"] for item in listed if item["why"]}


def test_the_pages_and_the_guard_judge_every_state_alike(both_tests):
    """Each case is made, asked of both and rolled back; every wrong one is named."""
    wrong = {}
    with web_login():
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        for name, (case, expected) in CASES.items():
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL session_replication_role = replica")
                bare(cursor, SAMPLE, TICKET, MESSAGE)
                if "cancel" in case:
                    bare(cursor, *CANCELLED)
                rows = both_tests | {"unsent": unsent_email(both_tests)}
                arrange(cursor, rows, case)
                cursor.execute("SET LOCAL session_replication_role = origin")
                found, why = answers(rows)
                admits = guard_admits(cursor, rows)
                transaction.set_rollback(True)
            if (found, admits) != (expected, expected == "counts"):
                wrong[name] = (found, admits)
            if why != WHY.get(name, why):
                wrong[f"{name}, why"] = why
    assert not wrong
    assert OutboxMessage.objects.get(pk=both_tests["message"]).state == "delivered"


def test_the_migrations_check_refuses_the_old_guard():
    """0296's closing check fails on 0210's guard and passes on its own, and the file
    runs whole over either."""
    text = (FILES / "migrations/0296_family_test_counts.sql").read_text("utf-8")
    old = definition_before("0296", GUARD)
    acl = text[text.index("SELECT set_config(") : text.index("true);") + len("true);")]
    check = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(acl)
        cursor.execute(check)
        for definition, words in (
            (old, "was not replaced"),
            (
                f"{definition_before('9999', GUARD)}"
                f"\nALTER FUNCTION public.{GUARD}() SECURITY DEFINER;",
                "changed its rights",
            ),
            (
                f"GRANT EXECUTE ON FUNCTION public.{GUARD}() TO PUBLIC;",
                "lost or changed its grants",
            ),
        ):
            with (
                pytest.raises(DatabaseError, match=f"Migration 0296:.*{words}"),
                transaction.atomic(),
            ):
                cursor.execute(definition)
                cursor.execute(check)
        cursor.execute(old)
        cursor.execute(text)
        cursor.execute(text)
        transaction.set_rollback(True)
