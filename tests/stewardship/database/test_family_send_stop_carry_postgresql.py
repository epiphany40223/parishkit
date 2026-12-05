"""A stopped send stays stopped when its email's text is edited (#2553).

Each test stops a Family send as Stop this send's tests do (#531), then
applies a change through the real configuration installer. A change that
differs only in the email (a Pages and emails change: its
``template_version`` and ``subject``) makes a new revision, and frozen file
0216's carry copies the stop to it in the activation's own transaction, so
planning never sees the new revision unstopped; Send to the rest (#2546)
then sends the new text to the Families the stop skipped. A change of date
or time carries nothing, Testing and Production stops are carried each in
its own mode, and the stop guard admits a carried stop only from inside
the activation. See the background-processing spec, "Keeping a stop across
an email change".
"""

import re
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils.html import escape

from parishkit.stewardship.accounts import family_send_rest_commands as rests
from parishkit.stewardship.accounts.configuration_requests import record_request
from parishkit.stewardship.accounts.content_forms import revision_patch
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleOccurrence,
    ScheduleSelection,
)
from parishkit.stewardship.jobs import send_rest_offer
from parishkit.stewardship.jobs.outbox_models import OutboxMessage, OutboxRender
from parishkit.stewardship.jobs.send_progress import read_send

from ..test_content_forms import fields
from ..test_request_patch import parish_patch
from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import campaign_clock
from .test_configuration_service_postgresql import (  # noqa: F401
    as_config_installer,
    config_role,
)
from .test_family_mail_bulk_postgresql import EXTRA, due, families, plan  # noqa: F401
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import (
    PAGE,
    emails_of,
    install,
    invitation,
    offer_state,
    post,
    requested,
    send_everything,
    stopped_after_first,
    token_of_body,
)
from .test_family_send_stop_postgresql import production, stop
from .test_testing_pause_postgresql import statement

pytestmark = pytest.mark.django_db(transaction=True)

CORRECTED = "A corrected subject"
# The content review's Stays stopped group (#2553).
STAYS = '<h4 id="content-review-stopped">Stays stopped</h4>'


def email_change(harness, subject=CORRECTED):
    """The patch of a Pages and emails change to the invitation's email:
    its subject, which switches every schedule sending that email."""
    document = harness.service.store.active().document()
    template = invitation().current_revision.values["template_version"]
    previous = next(
        row for row in document["sections"]["content"] if row["id"] == template
    )
    patch, affected = revision_patch(
        document, harness.campaign, previous, previous["values"] | {"subject": subject}
    )
    assert [schedule["id"] for schedule in affected] == [str(invitation().pk)]
    return patch


def apply(harness, patch):
    """Record and apply ``patch`` through the configuration installer, as
    an Administrator's change is applied; returns the request id."""
    receipt = record_request(
        base_digest=harness.service.store.active().digest,
        patch=patch,
        actor_id=uuid4(),
        request_key=uuid4(),
        correlation_id=uuid4(),
    )
    assert install(harness, receipt.request_id).state == "applied"
    return receipt.request_id


def test_a_change_to_the_email_keeps_the_send_stopped_until_sent_to_the_rest(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A stopped invitation's email is corrected on Pages and emails. The
    review lists it under Stays stopped with the Families the stop skipped;
    applying makes a new revision with the stop carried to it (the
    original's actor and time, the change's correlation, and the stop and
    revision it came from), and planning emails nobody. The panel keeps
    the stopped send's counts, the offer line names the new revision, and
    its preview says who got the stopped send. Send to the rest then sends
    the corrected text to the skipped Families only."""
    harness, path = families
    admin, _ = signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    stopped = invitation()
    original = FamilySendStop.objects.get()
    with campaign_clock(later):
        # The editor's review: the invitation stays stopped, with the
        # Families Send to the rest would email.
        document = harness.service.store.active().document()
        template = stopped.current_revision.values["template_version"]
        slot = next(
            row for row in document["sections"]["content"] if row["id"] == template
        )["values"]["slot"]
        editor = f"/admin/campaign/content/email/{slot}/{template}/"
        page = admin.get(editor)
        assert page.status_code == 200
        # The banner box as saved, so only the subject changes.
        box = re.search(r'<input[^>]*name="show_banner"[^>]*>', page.content.decode())
        banner = {"show_banner": "on"} if box and "checked" in box[0] else {}
        review = admin.post(
            editor,
            fields(
                base_digest=harness.service.store.active().digest,
                action="preview",
                subject=CORRECTED,
                html=slot_html(document, template),
                csrfmiddlewaretoken=admin.cookies["pk_admin_csrf"].value,
                **banner,
            ),
        )
        assert review.status_code == 200, review.content.decode()[:2000]
        body = review.content.decode()
        assert STAYS in body
        stays = body.split(STAYS)[1]
        assert "<li data-stays-stopped>Initial invitation — " in stays
        assert (
            f"Use Send to the rest on the Mail queue to email the {EXTRA} "
            "Families the stop skipped." in stays
        )
        assert "Already sent</h4>" not in body
        assert "switches these schedules" not in body
        apply(harness, email_change(harness))
    renewed = invitation()
    assert renewed.current_revision_id != stopped.current_revision_id
    assert renewed.current_revision.due_at == stopped.current_revision.due_at
    assert renewed.current_revision.values["subject"] == CORRECTED
    carried = FamilySendStop.objects.get(revision_id=renewed.current_revision_id)
    selection = ScheduleSelection.objects.get(
        selected_revision_id=renewed.current_revision_id
    )
    assert (carried.actor_id, carried.created_at) == (
        original.actor_id,
        original.created_at,
    )
    assert (carried.mode, carried.production_cycle, carried.rehearsal_epoch_id) == (
        original.mode,
        original.production_cycle,
        original.rehearsal_epoch_id,
    )
    assert carried.correlation_id == selection.correlation_id
    assert carried.correlation_id != original.correlation_id
    assert carried.impact == {
        "skipped": 0,
        "cancelled": 0,
        "sending": 0,
        "unknown": 0,
        "busy": 0,
        "unreached": None,
        "carried_from": str(original.pk),
        "stopped_revision": str(stopped.current_revision_id),
    }
    with campaign_clock(later + timedelta(minutes=1)):
        # Planning emails nobody: the new revision is stopped too.
        send_everything(harness, path)
        assert not ScheduleOccurrence.objects.filter(
            revision_id=renewed.current_revision_id
        ).exists()
        assert len(provider.calls) == 1
        # The panel keeps the stopped send, with what it sent; the offer
        # names the new revision, ready to send the new text to the rest.
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
        assert counts.revision_id == stopped.current_revision_id
        assert counts.sent == 1 and counts.stopped_at == original.created_at
        offer = send_rest_offer.read_offer(harness.campaign, "testing", 0, _now())
        assert offer.revision_id == renewed.current_revision_id
        assert offer.stopped_revision == stopped.current_revision_id
        assert offer.state == "ready" and offer.families == EXTRA
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "ready"
        preview = post(admin, action="rest_preview")
        body = preview.content.decode()
        assert "1 Family got it before the stop." in body
        assert f"Families who get it: {EXTRA}." in body
        assert CORRECTED in body.split("data-rest-sample>")[1]
        token = token_of_body(body)
        assert rests.binding(token)["revision"] == str(renewed.current_revision_id)
        assert post(admin, action="rest_confirm", token=token).status_code == 200
        assert install(harness, requested().get().pk).state == "applied"
    rest = invitation()
    assert rest.current_revision_id != renewed.current_revision_id
    # Send to the rest's own change moves the time, for an invitation one
    # minute before the stopped revision's (#2563), the same with the stop
    # carried: it carries nothing.
    assert rest.current_revision.due_at == stopped.current_revision.due_at - timedelta(
        minutes=1
    )
    assert not FamilySendStop.objects.filter(
        revision_id=rest.current_revision_id
    ).exists()
    with campaign_clock(later + timedelta(minutes=2)):
        send_everything(harness, path)
    again = emails_of(rest)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert reached not in {message.family_id for message in again}
    # Every render of every new email has the corrected subject.
    renders = OutboxRender.objects.filter(message__in=again)
    assert {render.message_id for render in renders} == {m.pk for m in again}
    assert all(CORRECTED in render.subject for render in renders)
    assert len(provider.calls) == 1 + EXTRA


def slot_html(document, template):
    """The saved HTML of the email ``template`` names, as its editor shows it."""
    row = next(row for row in document["sections"]["content"] if row["id"] == template)
    return row["values"]["html"]


def test_a_change_of_date_or_time_does_not_carry_the_stop(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A change that moves the stopped schedule (here its time, with its
    email changed too) is a deliberate new send: no stop is carried, and
    the new revision is owed to the Families the stop skipped."""
    harness, path = families
    signed_in()
    provider, reached, later = stopped_after_first(harness, path, monkeypatch)
    stopped = invitation()
    moved = email_change(harness)
    for operation in moved:
        if operation["section"] == "schedules":
            operation["values"]["time"] = "23:00:00"
    with campaign_clock(later):
        apply(harness, moved)
    renewed = invitation()
    assert renewed.current_revision.due_at != stopped.current_revision.due_at
    assert FamilySendStop.objects.count() == 1
    assert not FamilySendStop.objects.filter(
        revision_id=renewed.current_revision_id
    ).exists()
    with campaign_clock(
        max(later, renewed.current_revision.due_at) + timedelta(minutes=1)
    ):
        send_everything(harness, path)
    again = emails_of(renewed)
    assert again.count() == EXTRA
    assert reached not in {message.family_id for message in again}


def test_testing_and_production_stops_are_carried_apart(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A send stopped in Testing and again in Production: after go-live the
    Testing stop is no longer in force (its rehearsal ended), so a change to
    the email carries only the Production stop, in its own mode and cycle,
    and Production planning emails nobody."""
    harness, path = families
    signed_in()
    with campaign_clock(due()):
        testing = stop(harness.campaign)
    assert testing.mode == "testing" and testing.rehearsal_epoch_id is not None
    harness = production(harness)
    signed_in()
    with campaign_clock(due()):
        live = stop(harness.campaign)
        assert (live.mode, live.rehearsal_epoch_id) == ("production", None)
        apply(harness, email_change(harness))
        renewed = invitation()
        carried = FamilySendStop.objects.get(revision_id=renewed.current_revision_id)
        assert (carried.mode, carried.production_cycle) == (
            "production",
            harness.campaign.production_cycle,
        )
        assert carried.impact["carried_from"] == str(live.pk)
        assert FamilySendStop.objects.count() == 3
        plan()
    assert not ScheduleOccurrence.objects.exists()
    sends = OutboxMessage.objects.filter(purpose__in=("initial", "reminder"))
    assert not sends.exists()


def test_the_guard_refuses_a_carried_stop_outside_the_activation(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """A stop naming carried_from is admitted only from inside the schedule
    activation: a direct insert (even an exact copy of a stop in force, as
    the web or the owner could write it) is refused, and so is one written
    from inside another trigger outside an activation's statement."""
    harness, _ = families
    signed_in()
    with campaign_clock(due()):
        original = stop(harness.campaign)
        copy = {
            "id": uuid4(),
            "created_at": original.created_at,
            "impact": original.impact
            | {
                "carried_from": str(original.pk),
                "stopped_revision": str(original.revision_id),
                "unreached": None,
            },
        }
        with pytest.raises(DatabaseError, match="requires its schedule activation"):
            stop(harness.campaign, changed=copy)
        # From inside a trigger (the test's owner login makes one, and rolls
        # it back), but in no activation's statement: no selection of this
        # statement names the carried revision.
        columns = (
            "created_at,actor_id,correlation_id,campaign_id,definition_id,"
            "revision_id,mode,production_cycle,rehearsal_epoch_id,session_id,"
            "authenticated_at,preview_at,expires_at,expected_runtime_version"
        )
        forge = (
            "CREATE FUNCTION public.test_forge_carry() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN "
            f"INSERT INTO stewardship_family_send_stop(id,{columns},impact) "
            f"SELECT gen_random_uuid(),{columns},"
            "impact || jsonb_build_object('carried_from',id,'unreached',NULL) "
            f"FROM stewardship_family_send_stop WHERE id='{original.pk}'; "
            "RETURN NULL; END $$"
        )
        with (
            pytest.raises(DatabaseError, match="requires its schedule activation"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(forge)
            cursor.execute("CREATE TEMP TABLE forge(x int)")
            cursor.execute(
                "CREATE TRIGGER forge AFTER INSERT ON forge FOR EACH ROW "
                "EXECUTE FUNCTION public.test_forge_carry()"
            )
            cursor.execute("INSERT INTO forge VALUES (1)")
    assert list(FamilySendStop.objects.all()) == [original]


def test_the_review_and_offer_say_the_stop_stays_while_the_change_waits(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """While the change to the email is recorded but not applied, the offer
    line says the send stays stopped and Send to the rest then sends the new
    text (no longer that applying it sends the email)."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        receipt = record_request(
            base_digest=harness.service.store.active().digest,
            patch=email_change(harness),
            actor_id=uuid4(),
            request_key=uuid4(),
            correlation_id=uuid4(),
        )
        page = admin.get(PAGE).content.decode()
        assert offer_state(page) == "changing"
        assert escape(str(rests.CHANGE_WAITING)) in page
        assert "The send stays stopped" in str(rests.CHANGE_WAITING)
        assert install(harness, receipt.request_id).state == "applied"
        assert offer_state(admin.get(PAGE).content.decode()) == "ready"
    assert FamilySendStop.objects.count() == 2


FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0216_carry_send_stop.sql"
)
EARLIER = FROZEN.with_name("0208_family_send_stop.sql")
GUARD = "stewardship_family_send_stop_guard_v1"
# A selection record inserted directly, as the configuration installer's
# INSERT grant allows (the bootstrap and recovery logins share its grants):
# it names the stopped revision as replaced by the current one, under the
# applied configuration, with a version the definition never had.
FORGE = (
    "INSERT INTO stewardship_schedule_selection(id,definition_id,configuration_id,"
    "previous_revision_id,selected_revision_id,version,actor_id,correlation_id) "
    "VALUES (gen_random_uuid(),%s,%s,%s,%s,999999,NULL,gen_random_uuid())"
)


def untied_guard():
    """0216's guard without the tie of the selection record to the
    definition update that wrote it (the guard as first drafted for
    #2553), which admitted any selection record of the statement."""
    guard = statement(FROZEN.read_text(encoding="utf-8"), GUARD)
    untied, count = re.subn(
        r"\n\s*-- The definition update's own.*?"
        r"AND s\.correlation_id=d\.correlation_id\)",
        ")",
        guard,
        flags=re.DOTALL,
    )
    assert count == 1 and "s.version=d.version" not in untied
    return untied


def test_a_host_login_cannot_forge_a_carried_stop_with_a_selection_record(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    config_role,  # noqa: F811
):
    """A stopped invitation's email was changed before 0216 (so the send
    restarted with no carry), then an unrelated change was applied. The
    configuration installer login then inserts a selection record naming
    the stopped revision as replaced by the current one. That fires the
    carry, and the guard without its tie admitted the copy, attributed to
    the Administrator who stopped the send; the guard refuses it, because
    the record is not the definition update's own (that update holds the
    definition's version, unique per definition)."""
    harness, _ = families
    signed_in()
    with campaign_clock(due()):
        original = stop(harness.campaign)
        carry = "stewardship_schedule_selection {} TRIGGER family_send_stop_carry"
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE " + carry.format("DISABLE"))
        try:
            apply(harness, email_change(harness))
        finally:
            with connection.cursor() as cursor:
                cursor.execute("ALTER TABLE " + carry.format("ENABLE"))
        apply(harness, parish_patch(harness.service.store.active(), name="Renamed"))
        renewed = invitation()
        assert renewed.current_revision_id != original.revision_id
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT active_configuration_id FROM stewardship_system_configuration"
            )
            (configuration,) = cursor.fetchone()
        forge = [
            renewed.pk,
            configuration,
            original.revision_id,
            renewed.current_revision_id,
        ]
        # The untied guard admits the forgery (rolled back).
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(untied_guard())
            with as_config_installer():
                cursor.execute(FORGE, forge)
            forged = FamilySendStop.objects.get(revision_id=renewed.current_revision_id)
            assert forged.actor_id == original.actor_id
            assert forged.impact["carried_from"] == str(original.pk)
            transaction.set_rollback(True)
        with (
            pytest.raises(DatabaseError, match="requires its schedule activation"),
            as_config_installer(),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(FORGE, forge)
    assert list(FamilySendStop.objects.all()) == [original]


def test_0216s_do_block_passes_installed_and_refuses_each_old_definition():
    """0216's closing block passes as installed, and refuses 0208's guard
    (as 0208 installed it, a definer), the guard without its tie to the
    definition update, the carry without its trigger, the carry as an
    invoker and the carry executable by PUBLIC.

    Each refusal runs in a transaction that rolls back, so the installed
    definitions stay.
    """
    text = FROZEN.read_text(encoding="utf-8")
    block = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)
    guard = statement(EARLIER.read_text(encoding="utf-8"), GUARD)
    assert "pg_trigger_depth" not in guard and "SECURITY DEFINER" in guard
    carry = "public.stewardship_family_send_stop_carry_v1()"
    for old in (
        guard,
        untied_guard(),
        "DROP TRIGGER family_send_stop_carry ON public.stewardship_schedule_selection",
        f"ALTER FUNCTION {carry} SECURITY INVOKER",
        f"GRANT EXECUTE ON FUNCTION {carry} TO PUBLIC",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0216"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(old)
            cursor.execute(block)
