"""A mail schedule's settings changed while its emails go out (#4091).

The installer switches the settings file and then activates the change in the
database, which refuses to replace a schedule with an email being sent. The
file may never stay ahead: every page would answer 503.
"""

from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts import configuration_installation as installer
from parishkit.stewardship.accounts.configuration_installation import (
    DatabaseMaterializer,
    coherent_configuration,
)
from parishkit.stewardship.accounts.configuration_requests import _status
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.campaigns import admission
from parishkit.stewardship.campaigns.admission import CampaignAdmissionUnavailable
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import WORK_ORDER_LOCK
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status as task_status

from .auth_builders import signed_in
from .campaign_builders import campaign_clock, complete_empty_catchup
from .family_mail_builders import claim
from .response_builders import activate_response_service
from .task_logins import task_login
from .taskrun_builders import act
from .test_change_waits_postgresql import corrected_text, install, recorded
from .test_delivery_resolution_postgresql import resolve
from .test_family_auth_postgresql import family_service  # noqa: F401
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_outbox_boundaries_postgresql import sealed_inputs  # noqa: F401
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)


class Sending:
    """A live invitation with one email ready, and its corrected text recorded."""

    def __init__(self, harness):
        self.harness = harness
        self.store = harness.service.store
        self.definition = ScheduleDefinition.objects.get()
        self.message = prepare(harness)
        self.browser, _ = signed_in()
        self.base = self.store.active()
        self.request_id = recorded(self.store, corrected_text(self.definition))

    def begin(self):
        """The mail process begins to send the email."""
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            self.execution = claim(self.message)
            begin_submission(
                self.message.pk,
                self.execution.claim,
                private=self.harness.rings.private,
                public_origin="http://localhost:8000",
            )

    def finish(self, status):
        """The provider's answer for the email, as the mail process records it."""
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            finish_submission(
                self.message.pk,
                self.execution.claim,
                FamilyDeliveryResult(status, 1),
            )
        run = task_status(TaskRun.objects.get(pk=self.message.task_id))
        act(run, "complete" if status is Status.ACCEPTED else "permanent_failure")

    def settle(self):
        """An Administrator settles the email that nobody is sure of."""
        self.message.refresh_from_db()
        assert self.message.state == "delivery_unknown"
        resolve(self.harness, user("admin@example.org"), self.message, "confirm_unsent")

    def install(self):
        """One pass of the installer."""
        return install(self.store, self.request_id).state

    def state(self):
        """The change's newest checkpoint."""
        request = ConfigurationChangeRequest.objects.get(pk=self.request_id)
        return _status(request).state

    def goes_on(self):
        """The old settings are in use, no lock is left, and the pages answer."""
        assert self.store.active() == self.base
        assert coherent_configuration(self.store)
        assert not held()
        assert Client().get("/").status_code == 200
        assert self.browser.get(reverse("admin:index")).status_code == 200


def held():
    """Whether any session holds the work order."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
            "AND classid=%s AND objid=%s AND objsubid=2 AND granted)",
            WORK_ORDER_LOCK,
        )
        return cursor.fetchone()[0]


@pytest.fixture
def sending(family_mail, google):  # noqa: F811
    """``Sending`` at the moment its invitation is due."""
    harness = activate_response_service(family_mail)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        yield Sending(harness)


@pytest.mark.parametrize("answer", [Status.ACCEPTED, Status.UNKNOWN])
def test_an_email_begun_after_the_first_check_makes_the_change_wait(
    sending, monkeypatch, answer
):
    """The mail process begins just after the installer looked. The second look
    sees it, before the file is touched, and the change is applied later."""
    snapshot = installer.prepare_snapshot

    def begun_meanwhile(*args, **kwargs):
        """The first check has passed, and nothing is locked yet."""
        assert not held()
        sending.begin()
        return snapshot(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(installer, "prepare_snapshot", begun_meanwhile)
        patch.setattr(sending.store, "select", None)  # Never reached.
        with pytest.raises(CampaignAdmissionUnavailable):
            sending.install()
    assert sending.state() == "prepared"
    sending.goes_on()
    sending.finish(answer)
    if answer is Status.UNKNOWN:
        with pytest.raises(CampaignAdmissionUnavailable):
            sending.install()
        sending.goes_on()
        sending.settle()
    assert sending.install() == "applied"
    assert coherent_configuration(sending.store) and not held()


def test_no_batch_can_begin_from_the_last_check_to_the_activation(sending, monkeypatch):
    """Another connection can't take the work order in between, though the
    installer commits there. Its real login may take the lock."""
    other, seen = connection.copy(), []

    def free(moment):
        """Whether another connection could begin a batch at ``moment``."""
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", WORK_ORDER_LOCK)
            seen.append((moment, cursor.fetchone()[0]))

    def noting(owner, name):
        """Look just before and just after ``owner``'s step ``name``."""
        step = getattr(owner, name)

        def noted(*args, **kwargs):
            free(f"before {name}")
            result = step(*args, **kwargs)
            free(f"after {name}")
            return result

        monkeypatch.setattr(owner, name, noted)

    noting(installer, "prepare_snapshot")
    noting(sending.store, "select")
    noting(DatabaseMaterializer, "activate")
    try:
        with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
            assert sending.install() == "applied"
        free("at the end")
    finally:
        other.close()
    assert seen == [
        ("before prepare_snapshot", True),
        ("after prepare_snapshot", True),
        ("before select", False),
        ("after select", False),
        ("before activate", False),
        ("after activate", False),
        ("at the end", True),
    ]


def test_a_change_the_database_refuses_puts_the_file_back(sending, monkeypatch):
    """The second defence: both checks miss the email, and the database refuses.
    The site goes on with the old settings, and the change waits."""
    sending.begin()
    with monkeypatch.context() as patch:
        patch.setattr(admission, "schedules_in_flight", lambda *args, **kw: iter(()))
        with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
            for _ in range(2):
                with pytest.raises(DatabaseError, match="In-flight schedule work"):
                    sending.install()
                assert sending.state() == "prepared"
                assert sending.store.active() == sending.base
    sending.goes_on()
    sending.finish(Status.ACCEPTED)
    assert sending.install() == "applied"


def test_a_change_that_waits_for_an_email_is_never_failed(sending, monkeypatch):
    """However long an email is being sent, or Not sure it arrived: neither the
    checks' answer nor the refusal of an interrupted change counts (#4091)."""
    now = [0.0]
    monkeypatch.setattr(installer, "monotonic", lambda: now[0])
    request = ConfigurationChangeRequest.objects.get(pk=sending.request_id)

    def passes():
        """Twenty passes, one a minute; every other one finds the file ahead."""
        for minute in range(20):
            now[0] += 60
            if minute % 2 and sending.state() == "prepared":
                candidate = sending.store.read_version(request.candidate_version_id)
                sending.store.select(candidate)
                with pytest.raises(DatabaseError, match="In-flight schedule work"):
                    sending.install()
            else:
                with pytest.raises(CampaignAdmissionUnavailable):
                    sending.install()
            assert sending.store.active() == sending.base

    prepare_first(sending, monkeypatch)
    passes()
    sending.finish(Status.UNKNOWN)
    passes()
    assert sending.state() == "prepared"
    sending.settle()
    assert sending.install() == "applied"


def prepare_first(sending, monkeypatch):
    """The first pass prepares the change, and an email begins meanwhile."""
    snapshot = installer.prepare_snapshot

    def begun_meanwhile(*args, **kwargs):
        """The race that began it."""
        sending.begin()
        return snapshot(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(installer, "prepare_snapshot", begun_meanwhile)
        with pytest.raises(CampaignAdmissionUnavailable):
            sending.install()


def left_behind(sending):
    """The state in which an earlier release left the site for good: the file is
    switched, the request says so, and the database refuses the change."""
    request = ConfigurationChangeRequest.objects.get(pk=sending.request_id)
    materializer = DatabaseMaterializer(
        sending.store,
        actor_id=request.actor_id,
        correlation_id=uuid4(),
        request=request,
    )
    candidate = sending.store.read_version(request.candidate_version_id)
    sending.store.select(candidate)
    with materializer.lock():
        materializer.checkpoint("yaml_activated")
    assert Client().get("/").status_code == 503


def test_a_site_already_stopped_by_it_is_freed_at_the_next_pass(sending, monkeypatch):
    """An earlier release left the file ahead, with an email Not sure it arrived.
    The next pass puts the file back; a person settles the email in the Admin
    portal, and the change is then applied."""
    prepare_first(sending, monkeypatch)
    sending.finish(Status.UNKNOWN)
    left_behind(sending)

    with (
        task_login(ServiceRole.CONFIG_INSTALLER, exact=True),
        pytest.raises(DatabaseError, match="In-flight schedule work"),
    ):
        sending.install()
    sending.goes_on()
    with pytest.raises(CampaignAdmissionUnavailable):
        sending.install()
    sending.settle()
    assert sending.install() == "applied"
    assert coherent_configuration(sending.store)


@pytest.mark.parametrize("step", ["select", "activate"])
def test_an_installer_cut_off_after_the_switch_keeps_no_lock(
    sending, monkeypatch, step
):
    """PostgreSQL ends the session of an installer that is killed: its lock goes
    with it. The file is ahead only until the next pass applies the change."""
    owner = sending.store if step == "select" else DatabaseMaterializer
    name = "select" if step == "select" else "_activation"
    original, other = getattr(owner, name), connection.copy()

    def cut_off(*args):
        """End the installer's session around its step."""
        if step == "select":
            original(*args)
        pid = connection.connection.info.backend_pid
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
            assert cursor.fetchone()[0]
        return None if step == "select" else original(*args)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, cut_off)
            with pytest.raises(DatabaseError):
                sending.install()
    finally:
        other.close()
        connections.close_all()
    assert not held() and sending.state() == "prepared"
    assert sending.store.active() != sending.base
    assert sending.install() == "applied"
    assert coherent_configuration(sending.store) and not held()
