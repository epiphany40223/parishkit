"""HTTP identity flows must work with web's actual closed table/column grants."""

from uuid import uuid4

import pytest
from django.test import Client

from .response_builders import login
from .role_grants import web_login
from .test_family_auth_postgresql import family_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("method", ["code", "token"])
def test_family_exchange_under_operational_web_grants(family_service, method):  # noqa: F811
    """A real Family cookie and page prove every invoked ORM/SQL lock is admitted."""
    with web_login():
        if method == "code":
            client, response = login(family_service.code)
        else:
            client = Client(enforce_csrf_checks=True)
            response = client.get("/access/" + family_service.token)
        assert response.status_code == 302
        assert "pk_family" in client.cookies
        assert client.get("/family/").status_code == 200


def test_campaign_transaction_does_not_lock_immutable_projection(tmp_path):
    """The web role can lock runtime/campaign without UPDATE on YAML projections."""
    from parishkit.stewardship.campaigns.runtime import campaign_transaction

    from .campaign_builders import draft_campaign

    _, campaign, _ = draft_campaign(tmp_path)
    with (
        web_login(),
        campaign_transaction(campaign.pk, correlation_id=uuid4()) as (row, runtime),
    ):
        assert row.active_configuration.pk == campaign.active_configuration_id
        assert runtime.current_campaign_id == row.pk
