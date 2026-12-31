"""Alerts say what to do on the page they link (#4195, frozen 0297), and none is held
up by the change of words.

The outbox takes an alert only with the text that SQL makes of it. So these tests
send real alerts, with the real logins, tasks and guards, across the change: recorded
or queued before the upgrade and sent after it; opened under the older words and
ended under the new ones; and made by the release before on the new schema, which its
start check refuses, so that is a second safeguard. That SQL and Python say the same
for every kind is the fan-out test's.
"""

import json
from contextlib import contextmanager
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.domain import SystemMode
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import operational_content
from parishkit.stewardship.jobs.operational_content import (
    IncidentKind,
    IncidentLevel,
    render_alert,
)
from parishkit.stewardship.jobs.operational_dispatch import (
    cancel_reason,
    cancel_unsent,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_routing import notice_alert
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)

from .earlier_guards import (
    definition_before,
    words_before_0297,
    words_before_0299,
)
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_dispatch_postgresql import begin, claim, finish_submission
from .test_operational_fanout_postgresql import consume, schedule
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_send_alerts_postgresql import pass_time

pytestmark = pytest.mark.django_db(transaction=True)

CONTENT = "stewardship_ops_content_v2"
MATCHES = "stewardship_ops_render_matches_v1"
FROZEN = (SCHEMA_FILES / "migrations/0297_alert_words.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0297_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
OLDER_WORDS = words_before_0297()
WORDS = ("TITLES", "INSTRUCTIONS", "RESOLVED_INSTRUCTIONS")
# One with a text of its own as it opens and as it ends, one that names System health,
# one that 0299 (#4257) gave a text of its own since, and one of the automation kinds.
# All four send a message when they end.
KINDS = (
    IncidentKind.BACKUP_OFFSITE_FAILED,
    IncidentKind.PURGE_INCONSISTENCY,
    IncidentKind.SCHEDULER_LAG,
    IncidentKind.AUTOMATION_REFUSED,
)


def execute(*statements):
    """Run each statement, in one transaction."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in statements:
            cursor.execute(statement)


@pytest.fixture
def before_upgrade():
    """Both functions as the release before has them; the step upgrades, and goes on
    to today's words, which Python has."""
    newest = [definition_before("9999", name) for name in (CONTENT, MATCHES)]
    execute(*(definition_before("0297", name) for name in (CONTENT, MATCHES)))
    try:
        yield lambda: execute(FROZEN, *newest)
    finally:
        execute(*newest)


@pytest.fixture
def older_code(monkeypatch):
    """A context in which Python has the words of the release before."""

    @contextmanager
    def older():
        with monkeypatch.context() as patch:
            words = (words_before_0299()[0], *OLDER_WORDS)
            for name, older in zip(WORDS, words, strict=True):
                patch.setattr(operational_content, name, older)
            yield

    return older


def fail(*kinds):
    """Open an incident of each kind."""
    with work_transaction():
        for kind in kinds:
            record_observation(kind, IncidentLevel.CRITICAL, policy=IncidentPolicy())


def end(*kinds):
    """End the open incident of each kind."""
    with work_transaction():
        for kind in kinds:
            record_recovery(kind)


def queue(store):
    """Make the email of each alert that waits for one."""
    for identifier in schedule():
        assert consume(identifier, store)


def send(store):
    """Make and send every email that waits; what went out, by kind and phase.

    The newest of each incident goes first and replaces the others (#4434)."""
    queue(store)
    waiting = OperationalRecipient.objects.filter(outbox__state="pending").order_by(
        "-cohort__notice__incident_version"
    )
    sent = {}
    for recipient in waiting.select_related("outbox", "cohort__notice__incident"):
        outbox, notice = recipient.outbox, recipient.cohort.notice
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(outbox, store)
            with work_transaction():
                replaced = cancel_reason(outbox) == "later_alert"
                if replaced:
                    cancel_unsent(outbox, execution.claim, reason="later_alert")
            if replaced:
                continue
            begin(outbox, execution, store)
            finish_submission(
                outbox.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
        outbox.refresh_from_db()
        assert outbox.state == "delivered"
        text = outbox.render.text.split("\n\n")[1]
        # Every Administrator gets the same words.
        assert sent.setdefault((notice.incident.kind, notice.phase), text) == text
    assert not waiting.exists()
    return sent


def expected(phase, kinds, words=None):
    """What an alert of each kind says, now or in the ``words`` given."""
    if words is not None:
        return {(kind.value, phase): words[kind] for kind in kinds}
    logs = ("System logs", "")  # The kind without a link.
    page = {kind: operational_content.PAGES.get(kind, logs)[0] for kind in kinds}
    own, general = (
        (
            operational_content.RESOLVED_INSTRUCTIONS,
            "This condition has recovered. Open {} if follow-up is needed.",
        )
        if phase == "resolved"
        else (
            operational_content.INSTRUCTIONS,
            "Administrator attention is required. Open {} for details.",
        )
    )
    return {
        (kind.value, phase): own.get(kind, general.format(page[kind])) for kind in kinds
    }


def test_alerts_recorded_or_queued_before_the_upgrade_are_sent_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """Both go out once, with the new words."""
    store = routing[0]
    with older_code():
        send(store)  # The fixture's own.
        fail(*KINDS[:2])
        queue(store)
        texts = {row.outbox.render.text for row in OperationalRecipient.objects.all()}
        assert not any("Open System health" in text for text in texts)
        fail(*KINDS[2:])

    before_upgrade()

    assert send(store) == expected("opened", KINDS)
    assert send(store) == {}


def test_an_alert_opened_before_the_upgrade_ends_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """Its end is told in the new words, whichever words opened it."""
    store = routing[0]
    with older_code():
        fail(*KINDS)
        opened = send(store)
        assert opened.items() >= expected("opened", KINDS, OLDER_WORDS[0]).items()

    before_upgrade()

    assert send(store) == {}
    end(*KINDS)
    assert send(store) == expected("resolved", KINDS)


def test_the_release_before_could_send_every_alert_on_this_schema(
    routing,  # noqa: F811
    older_code,
):
    """With its own words: what was queued, what opens then, and the end of an alert
    that this release had opened. No update or rollback gets there (every service
    refuses another release's schema), so this is a second safeguard."""
    store = routing[0]
    fail(*KINDS[:2])
    assert send(store).items() >= expected("opened", KINDS[:2]).items()
    fail(KINDS[2])
    queue(store)

    with older_code():
        fail(KINDS[3])
        assert send(store) == expected("opened", KINDS[2:], OLDER_WORDS[0])
        end(*KINDS)
        assert send(store) == expected("resolved", KINDS, OLDER_WORDS[1])


def takes(notice, content, configuration, *, matches=MATCHES):
    """The outbox's own answer for one content of this notice."""
    recipient = "admin@example.org"
    proposed = content | {
        "configuration_id": str(configuration),
        "template_id": None,
        "sender": "sender@example.org",
        "reply_to": "reply@example.org",
        "intended_recipients": [recipient],
        "routed_recipients": [recipient],
    }
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {matches}(%s::jsonb,%s,%s,%s,'testing')",
            [json.dumps(proposed), notice.pk, configuration, recipient],
        )
        return cursor.fetchone()[0]


def test_the_outbox_takes_both_releases_words_and_no_others(
    routing,  # noqa: F811
    older_code,
):
    """For every kind, as it opens, comes again and ends."""
    store = routing[0]
    configuration = store.active().version_id
    changed = set()
    for kind in IncidentKind:
        fail(kind)
        pass_time(minutes=16)
        fail(kind)
        end(kind)
        for notice in OperationalNotice.objects.filter(incident__kind=kind.value):
            with work_transaction():
                alert = notice_alert(notice.pk, SystemMode.TESTING, configuration)
            new = asdict(render_alert(alert))
            with older_code():
                old = asdict(render_alert(alert))
            for words in (new, old):
                assert takes(notice, words, configuration), (kind, notice.phase)
            if new == old:
                # Unchanged words: not the general sentence of the release before.
                said = new["text"].split("\n\n")[1]
                general = OLDER_WORDS[0][IncidentKind.SCHEDULER_LAG]
                wrong = {key: text.replace(said, general) for key, text in new.items()}
                assert not takes(notice, wrong, configuration), kind
                continue
            changed.add((kind, notice.phase))
            for mixed in (
                new | {"html": old["html"]},
                old | {"html": new["html"]},
                old | {"text": old["text"] + " private"},
                new | {"subject": "private"},
                old | {"subject": "private"},
            ):
                assert not takes(notice, mixed, configuration)
    assert {(kind, "opened") for kind in KINDS} <= changed
    assert {(kind, "repeated") for kind in KINDS} <= changed
    assert {(kind, "resolved") for kind in KINDS} <= changed
    assert (IncidentKind.TASK_FAILED, "opened") in changed


def installed(cursor):
    """Both functions, whole, with their owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = ANY(%s) ORDER BY proname",
        [[CONTENT, MATCHES]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the functions before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for name in (CONTENT, MATCHES):
            cursor.execute(definition_before("0297~", name))
        fresh = installed(cursor)
        for name in (CONTENT, MATCHES):
            cursor.execute(definition_before("0297", name))
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 2 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
SIGNATURE = f"public.{MATCHES}(jsonb,uuid,uuid,text,text)"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    "content": (definition_before("0297", CONTENT), WRITTEN),
    "matches": (definition_before("0297", MATCHES), WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", "another owner"),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own functions, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0297.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
