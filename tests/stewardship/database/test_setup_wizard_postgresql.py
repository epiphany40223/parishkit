"""Wizard-only chrome, ordered Save-and-continue, stepper state and friendly pages."""

# ruff: noqa: F811 -- pytest resolves the imported fixture dependencies.

import re

import pytest
from django.test import Client

from parishkit.stewardship.accounts.setup_lookups import current_lookup
from parishkit.stewardship.accounts.setup_models import SetupAttempt
from parishkit.stewardship.accounts.setup_secret_models import SetupSealedCredential

from ..setup_samples import VALUES
from .legacy_setup_source import bind_load
from .role_grants import web_login
from .setup_builders import CANDIDATE, publish
from .setup_lookup_builders import answer_lookup
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_setup_views_postgresql import post, setup_http, started  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def save(browser, step, values):
    """Submit one public step at the attempt's current version."""
    version = str(SetupAttempt.objects.get().version)
    return post(browser, "/admin/setup/" + step, values | {"version": version})


def test_before_completion_admin_pages_route_to_the_wizard_only(setup_http, google):
    """Other Admin pages redirect, and the chrome offers no other destination."""
    with web_login():
        browser = started()
        for path in ("/admin/", "/admin/system/integrations/", "/admin/users/"):
            response = browser.get(path)
            assert response.status_code == 302, path
            assert response["Location"] == "/admin/setup"
        body = browser.get("/admin/setup").content
        assert b"Initial setup" in body
        for other in (
            b"Parish settings",
            b'href="/admin/users/"',
            b'href="/admin/parish/ministries/"',
        ):
            assert other not in body
        assert b"Sign out" in body


def test_background_work_stays_readable_during_setup(setup_http, google):
    """The header's background link shows a leftover setup load instead of bouncing."""
    browser = started()
    task, _ = bind_load(SetupAttempt.objects.get().pk)
    with web_login():
        body = browser.get("/admin/setup").content
        assert b'href="/admin/system/background/"' in body
        page = browser.get("/admin/system/background/")
        assert page.status_code == 200, page.content
        assert b"Initial ParishSoft data load" in page.content
        # A leftover load task opens its detail page only: its progress page
        # is gone (#2233).
        assert b"/admin/setup/source/" not in page.content
        detail = browser.get(f"/admin/system/background/{task.run_id}/")
        assert detail.status_code == 200
        assert b"Initial ParishSoft data load" in detail.content
        counts = browser.get("/admin/background/counts")
        # No critical problems in it: the wizard's pages draw no banner (#3766).
        assert counts.status_code == 200 and "critical" not in counts.json()
        # Commands under the same prefix remain closed until setup completes.
        command = post(
            browser, f"/admin/system/background/{task.run_id}/export-cleanup-retry/", {}
        )
        assert command.status_code == 503


def test_only_the_setup_topic_is_readable_during_setup(setup_http, google):
    """The wizard's pages draw a Help control at their own section of Set up
    Stewardship, which the Administrator may read as a page and as the
    panel's read; the help centre and every other topic stay closed until
    setup completes, and the sidebar draws no Help (#3196)."""
    topic = "/admin/help/set-up-stewardship/"
    panel = {"HTTP_X_PARISHKIT_READ": "passive", "HTTP_X_PARISHKIT_REGION": "help"}
    with web_login():
        browser = started()
        for path, anchor in (
            ("/admin/setup", ""),
            ("/admin/setup/parish", "#help-set-up-stewardship-parish"),
            (
                "/admin/setup/credentials/parishsoft",
                "#help-set-up-stewardship-parishsoft",
            ),
        ):
            body = browser.get(path).content
            assert f'data-help-toggle="{topic}{anchor}"'.encode() in body, path
            assert b'href="/admin/help/"' not in body, path
        page = browser.get(topic)
        assert page.status_code == 200
        assert b"Set up Stewardship" in page.content
        # The centre is closed, so neither its link nor Linked from is drawn.
        assert b"Linked from" not in page.content
        read = browser.get(topic, **panel)
        assert read.status_code == 200
        assert read["Cache-Control"].startswith("no-store")
        assert b"<h3>Set up Stewardship</h3>" in read.content
        for closed in (
            "/admin/help/",
            "/admin/help/users/",
            "/admin/help/SET-UP-STEWARDSHIP/",
            "/admin/help/held-emails/",
        ):
            response = browser.get(closed)
            assert response.status_code == 302, closed
            assert response["Location"] == "/admin/setup"
        # The panel's read of another topic is refused the same way.
        response = browser.get("/admin/help/users/", **panel)
        assert response.status_code == 302
        assert response["Location"] == "/admin/setup"
        # The topic links no Admin page: each is closed until setup completes.
        assert re.findall(rb'href="(/admin/[^"]*)"', read.content) == []
        # Signed out, the topic is the shared signed-out answer, page or panel.
        signed_out = Client(enforce_csrf_checks=True)
        for headers in ({}, panel):
            response = signed_out.get(topic, **headers)
            assert response.status_code == 403
            assert b"<h3>Set up Stewardship</h3>" not in response.content


def test_save_and_continue_follows_the_one_ordered_list(setup_http, google):
    """Each save goes to the next applicable page not done yet, including
    optional ones (wizard rule 8, #1476)."""
    from .setup_builders import publish

    publish("slack")
    with web_login():
        browser = started()
        assert save(browser, "mail", VALUES["mail"])["Location"] == (
            "/admin/setup/testing"
        )
        assert save(browser, "testing", VALUES["testing"])["Location"] == (
            "/admin/setup/credentials/google_workspace"
        )
        # The one Slack step takes the bot token too, and its save opens the
        # test that proves it (#1578).
        slack = {
            "enabled": "on",
            "channel_id": "CEXAMPLE",
            "candidate": "xoxb-synthetic-slack-token",
        }
        assert save(browser, "slack", slack)["Location"] == "/admin/setup/slack-test"
        disabled = {"channel_id": ""}
        assert save(browser, "slack", disabled)["Location"] == "/admin/setup/branding"
        # Outgoing email settings and Testing recipient are saved already, so
        # the Parish profile's save skips them to the first step not done,
        # the Google Workspace key, never landing on a completed step.
        assert save(browser, "parish", VALUES["parish"])["Location"] == (
            "/admin/setup/credentials/google_workspace"
        )
        # ParishSoft connection and its load are the last data-entry steps
        # (#1353).
        assert save(browser, "access", VALUES["access"])["Location"] == (
            "/admin/setup/credentials/parishsoft"
        )


def test_stepper_marks_current_done_and_unavailable_steps(setup_http, google):
    """The ordered stepper names states in text and links only open pages."""
    with web_login():
        browser = started()
        save(browser, "mail", VALUES["mail"])
        page = browser.get("/admin/setup/testing")
        assert page.status_code == 200
        body = page.content
        # Once in the step bar and once in each copy of the list (#1402): the
        # disclosure for narrow screens and the open copy for wide ones (#1404).
        assert body.count(b'aria-current="step"') == 3
        assert b'<ol class="setup-steps">' in body
        assert b"Completed" in body and b"Not available yet" in body
        assert b'href="/admin/setup/source"' not in body
        assert b'href="/admin/setup/mail"' in body  # Back
        assert b"Save and continue" in body
        # The family look on the converted base (#3075).
        assert b"stewardship/stewardship-setup.css" in body
        assert b"ui-v1.css" not in body


def test_unavailable_wizard_pages_explain_the_missing_step_in_html(setup_http, google):
    """A browser GET explains the prerequisite; POSTs keep the closed JSON.

    The first-campaign pages are gone (#142), and so is Review (#2145):
    their old addresses are no setup step at all.
    """
    with web_login():
        browser = started()
        finish = browser.get("/admin/setup/confirm")
        assert finish.status_code == 503
        assert b"Complete the required steps first" in finish.content
        for path in (
            "/admin/setup/campaign",
            "/admin/setup/schedules",
            "/admin/setup/preview",
        ):
            assert browser.get(path).status_code == 404, path
        posted = post(browser, "/admin/setup/campaign", {"version": "1"})
        assert posted.status_code == 404
        assert posted["Content-Type"] == "application/json"


def test_source_step_offers_the_check_only_after_its_prerequisites(setup_http, google):
    """The check form appears once the Parish profile and key are saved (#2201)."""
    publish("parishsoft")
    with web_login():
        browser = started()
        blocked = browser.get("/admin/setup/source")
        assert blocked.status_code == 200
        assert b"Save the Parish profile and ParishSoft connection" in blocked.content
        assert b'value="check"' not in blocked.content
        save(browser, "parish", VALUES["parish"])
        staged = post(
            browser,
            "/admin/setup/credentials/parishsoft",
            {
                "candidate": CANDIDATE.decode(),
                "version": str(SetupAttempt.objects.get().version),
            },
        )
        # The key's organization is chosen first, on the same page (#1554).
        assert staged["Location"] == "/admin/setup/credentials/parishsoft"
        waiting = browser.get("/admin/setup/source")
        assert b'value="check"' not in waiting.content
    answer_lookup()
    with web_login():
        lookup = current_lookup(SetupAttempt.objects.get().pk)
        chosen = post(
            browser,
            "/admin/setup/credentials/parishsoft",
            {
                "action": "choose",
                "lookup": str(lookup.identifier),
                "organization": "1",
                "version": str(SetupAttempt.objects.get().version),
            },
        )
        # The check is the page right after ParishSoft connection (#1353).
        assert chosen["Location"] == "/admin/setup/source"
        ready = browser.get("/admin/setup/source")
        assert b'value="check"' in ready.content


def test_credential_prerequisites_and_format_are_inline_form_errors(setup_http, google):
    """Nothing is staged, and the page re-renders instead of a JSON body."""
    with web_login():
        browser = started()
        page = browser.get("/admin/setup/credentials/google_workspace")
        assert page.status_code == 200
        assert b"Save the outgoing email settings and Testing recipient" in (
            page.content
        )
        response = post(
            browser,
            "/admin/setup/credentials/google_workspace",
            {"candidate": "{}", "version": str(SetupAttempt.objects.get().version)},
        )
        assert response.status_code == 400
        assert response["Content-Type"].startswith("text/html")
        assert b"Save the outgoing email settings" in response.content
        malformed = post(
            browser,
            "/admin/setup/credentials/parishsoft",
            {
                "candidate": "not a key",
                "version": str(SetupAttempt.objects.get().version),
            },
        )
        assert malformed.status_code == 400
        assert b"does not look like a ParishSoft API key" in malformed.content
        assert b"not a key" not in malformed.content
        assert not SetupSealedCredential.objects.exists()


def test_stepper_links_completed_steps_and_the_next_one_only(setup_http, google):
    """No jumping ahead in the stepper; finished work still counts."""
    with web_login():
        browser = started()
        body = browser.get("/admin/setup").content
        assert b'href="/admin/setup/parish"' in body
        # The next page waits for the Parish profile, the first unfinished one.
        assert b'href="/admin/setup/mail"' not in body
        save(browser, "mail", VALUES["mail"])
        body = browser.get("/admin/setup").content
        assert b'href="/admin/setup/mail"' in body  # completed stays reachable
        assert b'href="/admin/setup/testing"' not in body
        # The stepper grants and removes nothing: the page itself still opens.
        assert browser.get("/admin/setup/testing").status_code == 200
        body = browser.get("/admin/setup/source").content
        assert b"1 of 12 steps completed" in body
