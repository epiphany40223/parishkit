"""First-campaign draft sections, as the setup wizard saved them before #142.

Setup collects no campaign since #142, and its service code refuses the
first-campaign steps. A draft saved by the older release may still hold
them, though, and an attempt confirmed before the upgrade still finishes
with its campaign (``test_setup_preview_postgresql.before_142``). The
helpers here stage those sections straight into the draft, as that release
stored them; the SQL draft guards, which still constrain those steps, check
every write. The tests check those guards.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

from uuid import uuid4

import pytest
from django.db import DatabaseError, transaction

from parishkit.stewardship.accounts.setup_drafts import save_section
from parishkit.stewardship.accounts.setup_models import SetupDraftSection
from parishkit.stewardship.campaigns.work_locks import work_transaction

from ..content_factory import content
from .role_grants import web_login
from .setup_inputs import first_campaign, with_schedules
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_setup_staging_postgresql import setup_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_first_campaign_steps_are_refused_by_the_service(setup_service, monkeypatch):
    """Setup saves no first-campaign step since #142; the draft keeps its old one."""
    request, status, template, _ = with_schedules(setup_service, monkeypatch)
    with web_login():
        for step, values in (
            ("campaign", SetupDraftSection.objects.get(step="campaign").values),
            ("email_initial", template),
            ("schedules", {"records": []}),
        ):
            with pytest.raises(ValueError, match="Invalid public setup values"):
                save_section(
                    request,
                    setup_service,
                    status.attempt_id,
                    step=step,
                    values=values,
                    expected_version=status.version,
                )
    assert SetupDraftSection.objects.get(step="email_initial").values == template


def test_sql_schedule_owner_guard(setup_service, monkeypatch):
    """A direct web UPDATE cannot substitute another campaign for the owner."""
    request, status, _, row = with_schedules(setup_service, monkeypatch)
    row["values"]["campaign_id"] = str(uuid4())
    with (
        web_login(),
        pytest.raises(DatabaseError, match="original campaign"),
        transaction.atomic(),
        work_transaction(),
    ):
        saved = SetupDraftSection.objects.get(step="schedules")
        SetupDraftSection.objects.filter(pk=saved.pk).update(
            values={"records": [row]},
            version=saved.version + 1,
            actor_id=request.portal_session.principal_id,
        )


def test_sql_rejects_foreign_campaign_content(setup_service, monkeypatch):
    """The worker-independent web guard repeats attempt and content ownership."""
    request, status = first_campaign(setup_service, monkeypatch)
    with (
        web_login(),
        pytest.raises(DatabaseError, match="original campaign and slot"),
        transaction.atomic(),
        work_transaction(),
    ):
        SetupDraftSection.objects.create(
            attempt_id=status.attempt_id,
            step="page_welcome",
            values=content(str(uuid4())),
            actor_id=request.portal_session.principal_id,
        )
