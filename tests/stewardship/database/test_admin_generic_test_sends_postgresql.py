"""Testing sends and the ParishSoft refresh through ``pk-admin get``/``post``.

#2780 retired ``test sample-preview``/``test sample``, ``test
families-preview``/``test families``/``test status`` and ``refresh
start``/``refresh status``. Each page's whole flow, the review or read and
the action, works through the generic interface (#2779), proved here end
to end on the restricted web login: a paused live campaign's sample test email (Testing
refuses it, #4168), a chosen-Family
test and a manual full refresh. None of these pages confirms through a
review dialog, whose Apply ``post`` cannot submit yet.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
from dataclasses import replace

import pytest

from parishkit.stewardship.accounts import campaign_mail_views
from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    GeneralKeyring,
    Key,
    TokenPrivateKeyring,
)
from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.source.refresh_models import SourceRefreshRequest

from ..source_samples import source
from .admin_cli_helpers.generic import runner
from .automation_builders import paired
from .credential_builders import TestKeys
from .test_campaign_mail_postgresql import (  # noqa: F401
    IN_TESTING,
    campaign_test,
    deliver,
    queue,
)
from .test_family_mail_test_postgresql import family_test  # noqa: F401
from .test_source_families_postgresql import (  # noqa: F401
    publish,
    source_singletons,
)

pytestmark = pytest.mark.django_db(transaction=True)


def rings():
    """Family keyrings of the right types; these pages use none of them."""
    return TestKeys(
        GeneralKeyring([Key("g1", "active", b"g" * 32)]),
        CodeMacKeyring([Key("m1", "active", b"m" * 32)]),
        TokenPrivateKeyring([Key("t1", "active", b"t" * 32)]),
    )


def page(run, *argv, secret):
    """A personal-data page's document, written with ``--out -``."""
    code, body, errors = run.raw(*argv, "--out", "-", secret=secret)
    assert code == 0, errors
    return json.loads(body)


def with_hidden(document, name):
    """The page's one form that carries the hidden field ``name``."""
    [found] = [item for item in document["forms"] if name in (item.get("hidden") or {})]
    return found


def revision(path):
    """The email revision of a test email page's path."""
    return path.rstrip("/").rsplit("/", 1)[-1]


@pytest.fixture
def live_page(campaign_test, monkeypatch):
    """``campaign_test``, its page drawn as a paused live campaign's: the one that
    has a sample test (#4168). test_delivery_control_postgresql opens a real one."""
    prepare = campaign_mail_views.prepare
    monkeypatch.setattr(
        campaign_mail_views,
        "prepare",
        lambda *args: replace(prepare(*args), go_live_templates=None),
    )
    return campaign_test


def test_a_sample_test_email_is_sent_through_get_and_post(
    live_page, monkeypatch, tmp_path
):
    """``get campaign_mail`` signs the review; posting its form sends once."""
    service, _, path, _ = live_page
    run = runner(service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(service)
    target = f"revision_id={revision(path)}"
    shown = page(run, "get", "campaign_mail", target, secret=secret)
    send = with_hidden(shown, "preview_token")
    assert send["method"] == "post" and send["available"]
    saved = run.save(shown, "sample")
    code, body, errors = run.raw(
        "post", "--from", saved, "--form", send["id"], "--out", "-", secret=secret
    )
    assert code == 0, errors
    assert CampaignMailTest.objects.count() == 1


def test_testing_refuses_a_sample_posted_from_an_older_page(
    live_page, monkeypatch, tmp_path
):
    """In Testing the page has no such form, and one saved before is refused as not
    available: reading the page again would not help (#4168)."""
    service, _, path, _ = live_page
    run = runner(service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(service)
    target = f"revision_id={revision(path)}"
    older = page(run, "get", "campaign_mail", target, secret=secret)
    send = with_hidden(older, "preview_token")
    monkeypatch.setattr(campaign_mail_views, "_in_testing", IN_TESTING)
    code, body, errors = run.raw(
        "post",
        "--from",
        run.save(older, "sample"),
        "--form",
        send["id"],
        "--out",
        "-",
        secret=secret,
    )
    assert code == 1 and body == b"", errors
    assert '"not_available"' in errors and '"sample_in_testing"' in errors
    assert not CampaignMailTest.objects.exists()


def test_a_sample_test_after_an_unknown_one_needs_the_tick_and_yes(
    live_page, monkeypatch, tmp_path
):
    """While an earlier test may have arrived, the tick alone is refused before
    anything is sent (exit 4), and --yes alone by the page (#3762)."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    queue(live_page)
    monkeypatch.setattr(
        tasks, "submit_sample", lambda *args, **kwargs: DeliveryOutcome.UNKNOWN
    )
    assert deliver(live_page).state == "delivery_unknown"
    service, _, path, _ = live_page
    run = runner(service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(service)
    target = f"revision_id={revision(path)}"
    shown = page(run, "get", "campaign_mail", target, secret=secret)
    send = with_hidden(shown, "preview_token")
    assert send["confirm"] == "acknowledgement"
    argv = ("post", "--from", run.save(shown, "sample"), "--form", send["id"])
    argv += ("--out", "-")
    tick = "acknowledge_unknown=on"
    code, _, errors = run.raw(*argv, tick, secret=secret)
    assert code == 4, errors
    code, _, errors = run.raw(*argv, "--yes", secret=secret)
    assert code == 1, errors
    assert CampaignMailTest.objects.count() == 1
    code, _, errors = run.raw(*argv, tick, "--yes", secret=secret)
    assert code == 0, errors
    assert CampaignMailTest.objects.count() == 2


def test_a_chosen_family_test_is_reviewed_and_sent_through_post(
    family_test, auth_service, monkeypatch, tmp_path
):
    """The page's check draws the review; its send form requests the test."""
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service)
    target = f"revision_id={revision(family_test[3])}"
    shown = page(run, "get", "campaign_mail_families", target, secret=secret)
    saved = run.save(shown, "families")
    code, body, errors = run.raw(
        "post",
        "--from",
        saved,
        "--form",
        "preview",
        "families=1",
        "--out",
        "-",
        secret=secret,
    )
    assert code == 0, errors
    review = json.loads(body)
    assert not FamilyMailTest.objects.exists()
    send = with_hidden(review, "preview")
    # Send has no acknowledgement field (#3227): only the signed review.
    assert send["available"] and not send.get("fields")
    saved = run.save(review, "review")
    argv = ("post", "--from", saved, "--form", send["id"])
    # A privileged action: refused without --yes, where the action is taken.
    code, _, errors = run.raw(*argv, "--out", "-", secret=secret)
    assert code == 4, errors
    assert not FamilyMailTest.objects.exists()
    code, _, errors = run.raw(*argv, "--yes", "--out", "-", secret=secret)
    assert code == 0, errors
    assert FamilyMailTest.objects.count() == 1


def test_a_full_refresh_is_requested_through_get_and_post(
    auth_service, google, source_singletons, monkeypatch, tmp_path
):
    """``get source_refresh`` reads the page; its form requests the refresh."""
    publish(source())
    run = runner(auth_service, monkeypatch, tmp_path, rings())
    _, secret, _ = paired(auth_service)
    code, shown, _ = run("get", "source_refresh", secret=secret)
    assert code == 0, shown
    request = with_hidden(shown, "request_key")
    assert request["available"] and request["target"]["page"] == "source_refresh"
    saved = run.save(shown, "refresh")
    code, landed, _ = run(
        "post", "--from", saved, "--form", request["id"], secret=secret
    )
    assert code == 0, landed
    assert SourceRefreshRequest.objects.count() == 1
    # The same page form again (its request key) requests nothing more.
    code, again, _ = run(
        "post", "--from", saved, "--form", request["id"], secret=secret
    )
    assert code == 0, again
    assert SourceRefreshRequest.objects.count() == 1
