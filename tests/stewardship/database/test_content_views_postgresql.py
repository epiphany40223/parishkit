"""Real-session content editing, sanitization, immutable revisions and mail impacts."""

import json
import re
from html import unescape
from uuid import uuid4

import pytest
from django.test import Client

from parishkit.stewardship.accounts import schedule_local
from parishkit.stewardship.accounts.content_history import retained_content
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign, CampaignWorkGate
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.web.presentation import instant

from ..content_factory import content
from ..error_page_ways import ways
from ..policy_factory import address
from ..test_content_forms import fields
from .auth_builders import signed_in, unguarded
from .campaign_builders import add_draft, change, command
from .task_logins import task_login
from .test_campaign_views_postgresql import apply, post
from .test_parish_views_postgresql import token

pytestmark = pytest.mark.django_db(transaction=True)

# The email tables' Delete dialog posts here (#879).
DELETE = "/admin/campaign/content/deletion/"
# The tab that lists the emails.
EMAILS = "?tab=emails"


def setup(store):
    """Begin with a real applied current draft and a legacy unresolved mail template."""
    result, _, schedule = add_draft(store, store.active(), uuid4())
    assert result.state == "applied"
    campaign = Campaign.objects.get()
    return campaign, "/admin/campaign/content/", schedule


def values(store, **changes):
    """Submit HTML form values, not raw YAML patches or browser role declarations."""
    return fields(base_digest=store.active().digest, action="preview", **changes)


def removal(body):
    """The editor's Delete this email or Remove this page's text: whether its
    form is drawn, and the reason beside it while it can't be used."""
    reason = re.search(r'id="content-remove-reason">(.*?)</p>', body, re.S)
    return 'id="content-remove-form"' in body, unescape(reason[1]) if reason else ""


def test_page_content_apply_sanitizes_samples_and_replays(auth_service, google):
    """Preview emits sanitized fictional data; confirmation installs separately."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    path = catalog + "page/welcome/"
    browser, _ = signed_in()
    assert browser.get(catalog).status_code == 200
    editor = browser.get(path)
    assert editor.status_code == 200
    # Web-only pages offer no plain-text controls (#259); typed text is ignored
    # and the stored plain text is always generated from the HTML.
    assert b"data-plain-text" not in editor.content
    response = post(
        browser,
        path,
        values(
            store,
            html='<p onclick="unsafe()">Hi {{ family_name }}</p>'
            "<script>steal()</script>",
            generate_text="",
            text="Typed text is ignored",
        ),
    )
    assert b"Hi Sample<" in response.content and b"steal()" not in response.content
    # The review says once what its highlighted sample values are (#3227 D19).
    assert response.content.count(b'class="help content-sample-legend"') == 1
    assert b"text is filled in for each Family; here it shows" in response.content
    proposal = token(response)
    accepted = post(browser, path, {"action": "confirm", "preview": proposal})
    apply(store, accepted)
    snapshot = SystemConfiguration.objects.get().active_configuration
    row = snapshot.content_versions.get()
    assert row.html == "<p>Hi {{ family_name }}</p>"
    assert row.text == "Hi {{ family_name }}"
    campaign.refresh_from_db()
    assert campaign.active_configuration.values["content_versions"]["welcome"] == str(
        row.record_id
    )
    assert (
        post(browser, path, {"action": "confirm", "preview": proposal})["Location"]
        == accepted["Location"]
    )
    assert b"Hi {{ family_name }}" in browser.get(path).content


@pytest.mark.parametrize(
    "changes",
    [
        {"html": "{{ unknown }}"},
        {"html": ["One", "Two"]},
        {"subject": "Unexpected page subject"},
        {"mode": "production"},
    ],
)
def test_content_invalid_fields_never_create_requests(auth_service, google, changes):
    """Unsupported placeholders and hidden/repeated fields fail before intake."""
    store = auth_service.store
    _, path, _ = setup(store)
    browser, _ = signed_in()
    count = ConfigurationChangeRequest.objects.count()
    assert (
        post(browser, path + "page/welcome/", values(store, **changes)).status_code
        == 400
    )
    assert ConfigurationChangeRequest.objects.count() == count


def test_email_edit_reconciles_subject_and_preserves_unrelated_templates(
    auth_service, google
):
    """One template update changes exactly its referenced schedules in one request."""
    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    row = content(str(campaign.pk), kind="email", slot="initial")
    other = content(str(campaign.pk), kind="email", slot="initial", subject="Other")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **row},
                {"operation": "add", "section": "content", **other},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": schedule["id"],
                    "values": {
                        "template_version": row["id"],
                        "subject": row["values"]["subject"],
                    },
                },
            ],
        ).state
        == "applied"
    )
    browser, _ = signed_in()
    path = catalog + "email/initial/" + row["id"] + "/"
    assert browser.get(path).status_code == 200
    preview = post(
        browser,
        path,
        values(
            store,
            subject="Revised invitation",
            html="<p>{{ family_code }} {{ family_url }}</p>",
        ),
    )
    assert b"Schedules using this template" in preview.content
    # The schedule's send is its moment, shown in the browser's zone (#558),
    # not its campaign-local date and time.
    section = preview.content.decode().split("Schedules using this template")[1]
    section = section.split("</section>")[0]
    moment = schedule_local.instant(
        schedule["values"], campaign.active_configuration.values["timezone"], None
    )
    assert f'Initial invitation — <time datetime="{instant(moment)}"' in section
    assert "data-local-instant" in section
    assert schedule["values"]["date"] not in section.replace(instant(moment), "")
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    snapshot = SystemConfiguration.objects.get().active_configuration
    assert snapshot.content_versions.count() == 2
    assert snapshot.schedule_revisions.get().values["subject"] == "Revised invitation"
    assert snapshot.content_versions.filter(record_id=other["id"]).exists()
    assert browser.get(path).status_code == 409


def test_email_review_works_in_a_campaign_with_a_report_email(auth_service, google):
    """A campaign that holds a report email still reviews email changes (#2029).

    Report emails (#1786) are schedule records too; the review lists the
    schedules the change switches and leaves the report email out, since it
    sends no email template.
    """
    from .report_builders import add_report

    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    add_report(store, campaign, name="Daily report email")
    row = content(str(campaign.pk), kind="email", slot="initial")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **row},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": schedule["id"],
                    "values": {
                        "template_version": row["id"],
                        "subject": row["values"]["subject"],
                    },
                },
            ],
        ).state
        == "applied"
    )
    browser, _ = signed_in()
    path = catalog + "email/initial/" + row["id"] + "/"
    preview = post(
        browser,
        path,
        values(
            store,
            subject="Revised invitation",
            html="<p>{{ family_code }} {{ family_url }}</p>",
        ),
    )
    assert preview.status_code == 200
    section = preview.content.decode().split("Schedules using this template")[1]
    section = section.split("</section>")[0]
    assert re.findall(r"<li>([^<]+?) — ", section) == ["Initial invitation"]
    assert "Daily report email" not in section
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    snapshot = SystemConfiguration.objects.get().active_configuration
    assert (
        snapshot.schedule_revisions.get(record_id=schedule["id"]).values["subject"]
        == "Revised invitation"
    )


def test_email_review_lists_schedules_in_order_by_name_and_sent_apart(
    auth_service, google, monkeypatch
):
    """The review lists the email's schedules in sending order, named as Dates
    and mail schedules names them, with the ones that already sent apart
    (pk-local R40c F2): Apply switches them too, but never resends them.
    """
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import content_views

    from ..campaign_factory import schedule as schedule_record

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    row = content(str(campaign.pk), kind="email", slot="reminder")
    # Saved out of date order; each sends the same reminder email.
    reminders = [
        schedule_record(
            str(campaign.pk),
            kind="reminder",
            date=day,
            subject=row["values"]["subject"],
            template_version=row["id"],
        )
        for day in ("2054-10-20", "2054-10-06", "2054-10-13")
    ]
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **row}]
            + [
                {"operation": "add", "section": "schedules", **reminder}
                for reminder in reminders
            ],
        ).state
        == "applied"
    )
    # The October 6 reminder has sent and the October 13 one failed with no
    # delivery; the review reads the same counts as Dates and mail
    # schedules, at a moment after both. The failed one sent to no Family, so
    # it stays with the schedules the change switches, not under Already sent.
    sent = reminders[1]["id"]
    failed = reminders[2]["id"]
    monkeypatch.setattr(
        content_views,
        "shown_summary",
        lambda _campaign: {sent: {"delivered": 3}, failed: {"failed": 2}},
    )
    monkeypatch.setattr(
        content_views,
        "timezone",
        SimpleNamespace(now=lambda: datetime(2054, 10, 14, tzinfo=UTC)),
    )
    browser, _ = signed_in()
    path = catalog + "email/reminder/" + row["id"] + "/"
    preview = post(
        browser,
        path,
        values(
            store,
            subject="Revised reminder",
            html="<p>{{ family_code }} {{ family_url }}</p>",
        ),
    )
    assert preview.status_code == 200
    section = preview.content.decode().split("Schedules using this template")[1]
    upcoming, already = section.split("</section>")[0].split("Already sent</h4>")
    assert re.findall(r"<li>(Reminder \d) — ", upcoming) == ["Reminder 2", "Reminder 3"]
    assert "switches these schedules" in upcoming
    assert re.findall(r"<li>(Reminder \d) — ", already) == ["Reminder 1"]
    assert "not sent them again" in already


def test_email_create_and_explicit_page_remove_with_web_grants(auth_service, google):
    """Narrow web grants suffice for preview/intake, without installer authority."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    browser, _ = signed_in()
    path = catalog + "email/reminder/"
    with task_login(ServiceRole.WEB):
        assert browser.get(catalog).status_code == 200
        assert browser.get(path).status_code == 200
        proposal = token(
            post(
                browser,
                path,
                values(
                    store,
                    subject="Reminder",
                    html="<p>{{ family_code }} {{ family_url }}</p>",
                ),
            )
        )
        accepted = post(browser, path, {"action": "confirm", "preview": proposal})
    apply(store, accepted)
    page = content(str(campaign.pk), slot="login_help")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **page}],
        ).state
        == "applied"
    )
    path = catalog + "page/login_help/"
    # Saved text that nothing else needs can be removed.
    assert removal(browser.get(path).content.decode()) == (True, "")
    proposal = token(post(browser, path, values(store, clear="on")))
    apply(store, post(browser, path, {"action": "confirm", "preview": proposal}))
    assert (
        not SystemConfiguration.objects.get()
        .active_configuration.content_versions.filter(kind="page")
        .exists()
    )


def test_nonstructural_content_edit_survives_lock_but_stale_preview_does_not(
    auth_service, google
):
    """Activation invalidates old previews without preventing fresh content edits."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    browser, _ = signed_in()
    path = catalog + "page/welcome/"
    proposal = token(post(browser, path, values(store)))
    command(campaign, uuid4(), Action.ACTIVATE)
    assert (
        post(browser, path, {"action": "confirm", "preview": proposal}).status_code
        == 409
    )
    proposal = token(post(browser, path, values(store)))
    apply(store, post(browser, path, {"action": "confirm", "preview": proposal}))


def test_content_stale_base_noop_and_route_scope(auth_service, google):
    """A signed preview cannot be confirmed at a different slot or campaign URL."""
    store = auth_service.store
    _, catalog, _ = setup(store)
    browser, _ = signed_in()
    path = catalog + "page/welcome/"
    assert (
        post(browser, path, values(store) | {"base_digest": "f" * 64}).status_code
        == 409
    )
    # An empty slot has nothing to remove: the button is drawn unavailable with
    # why (#563), and a removal posted anyway is still refused.
    assert removal(browser.get(path).content.decode()) == (
        False,
        "Nothing is saved here yet, so there is nothing to remove.",
    )
    assert post(browser, path, values(store, clear="on")).status_code == 400
    proposal = token(post(browser, path, values(store)))
    assert (
        post(
            browser,
            catalog + "page/review/",
            {"action": "confirm", "preview": proposal},
        ).status_code
        == 400
    )
    assert browser.get(catalog + "page/financial/").status_code == 404
    assert browser.get(catalog + "unknown/welcome/").status_code == 404
    # The never-sent critical alert (#913) is neither listed nor editable.
    assert b"Critical alert" not in browser.get(catalog + EMAILS).content
    assert browser.get(catalog + "email/critical_alert/").status_code == 404
    assert browser.get(path + "?html=hidden").status_code == 400
    assert post(browser, catalog, values(store)).status_code == 400


@pytest.mark.parametrize("error", [KeyError, IndexError])
def test_editor_defect_is_a_server_error_not_an_unknown_page(
    auth_service, google, monkeypatch, error
):
    """A KeyError or IndexError inside the editor is a 500, never a 404 (#2034).

    Both are LookupError subclasses, the view's "not found" type, so a
    broad catch once answered a defect (#2029) as an unknown page. A real
    unknown slot or email revision is still a 404.
    """
    from parishkit.stewardship.accounts import content_views

    _, catalog, _ = setup(store := auth_service.store)
    browser, _ = signed_in()
    browser.raise_request_exception = False
    assert browser.get(catalog + "page/financial/").status_code == 404
    unknown = f"{catalog}email/confirmation/{uuid4()}/"
    assert browser.get(unknown).status_code == 404

    def failed(*args):
        """Simulate a defect inside the editor, not a missing page."""
        raise error("PRIVATE-CONTENT-FAILURE")

    monkeypatch.setattr(content_views, "_shows_banner", failed)
    for response in (
        browser.get(catalog + "email/confirmation/"),
        post(browser, catalog + "email/confirmation/", values(store)),
    ):
        assert response.status_code == 500
        assert response.content == b"The request could not be completed.\n"
    # The intentional not-found answers are unchanged by the defect path.
    assert browser.get(unknown).status_code == 404


def test_receipt_template_edits_one_selection_and_retains_old_revision(
    auth_service, google
):
    """The direct-mail slot replaces its selection, not an arbitrary list member."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    row = content(str(campaign.pk), kind="email", slot="confirmation", subject="Before")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **row}],
        ).state
        == "applied"
    )
    before = SystemConfiguration.objects.get().active_configuration
    browser, _ = signed_in()
    path = catalog + "email/confirmation/"
    with task_login(ServiceRole.WEB):
        listing = browser.get(catalog + EMAILS).content
        assert b"Each Submit, right away" in listing and b"Before" in listing
        assert b"Before" in browser.get(path).content
        preview = post(browser, path, values(store, subject="After"))
        assert b"Submitted:" in preview.content and b"Questions:" not in preview.content
        accepted = post(browser, path, {"action": "confirm", "preview": token(preview)})
    apply(store, accepted)
    current = SystemConfiguration.objects.get().active_configuration
    assert (
        current.content_versions.filter(kind="email", slot="confirmation").count() == 1
    )
    assert current.content_versions.get(slot="confirmation").subject == "After"
    assert before.content_versions.get(record_id=row["id"]).subject == "Before"
    assert browser.get(path + row["id"] + "/").status_code == 409


def test_an_emails_earlier_address_says_that_it_was_changed(auth_service, google):
    """Back after a save, and after two (#4493): the page says so, with the way to the
    email, to an Administrator alone. A deleted email, one that never was and an
    address of another type stay unknown."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    owner = str(campaign.pk)

    def email(subject, slot="reminder"):
        """One new text of an email."""
        return content(owner, kind="email", slot=slot, subject=subject)

    def page(row, slot="reminder"):
        """What the address of ``row`` answers, as a browser reads it."""
        return browser.get(
            f"{catalog}email/{slot}/{row['id']}/", HTTP_ACCEPT="text/html"
        )

    first, other, receipt = email("First"), email("Other"), email("R", "confirmation")
    added(store, campaign, first)
    added(store, campaign, other, receipt)
    edits = [first, email("Second"), email("Third")]
    for old, new in zip(edits, edits[1:], strict=False):
        patch = [
            {"operation": "remove", "section": "content", "id": old["id"]},
            {"operation": "add", "section": "content", **new},
        ]
        assert change(store, store.active(), uuid4(), patch).state == "applied"
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        assert page(edits[2]).status_code == 200
        for old in edits[:2]:
            answer = page(old)
            assert answer.status_code == 409
            html = unescape(answer.content.decode())
            assert "This email was changed since." in html
            assert "Open it again from Pages and emails." in html
            assert f'href="{catalog}{EMAILS}"' in html
            assert "not found" not in html
            # A script reads the same words, and that the page is out of date.
            refusal = browser.get(f"{catalog}email/reminder/{old['id']}/").json()
            assert refusal["refusal"]["link"]["url"] == catalog + EMAILS
            # So does the email's test page. Neither leads back to the other, whose
            # address is gone too; another page is still the way back.
            editor, test = (
                f"{catalog}{kind}/{old['id']}/" for kind in ("email/reminder", "test")
            )
            here = answer.wsgi_request.build_absolute_uri("/").rstrip("/")
            only = [("primary", catalog + EMAILS, "Pages and emails")]
            for path, came in ((editor, test), (test, editor)):
                answer = browser.get(
                    path, HTTP_ACCEPT="text/html", HTTP_REFERER=here + came
                )
                assert answer.status_code == 409
                html = answer.content.decode()
                assert "This email was changed since." in html
                assert ways(html) == only
            logs = "/admin/system/logs/"
            answer = browser.get(
                editor, HTTP_ACCEPT="text/html", HTTP_REFERER=here + logs
            )
            assert ways(answer.content.decode())[0][1] == logs
        # Another type's address, and an ID that no applied text had.
        for slot in ("initial", "confirmation"):
            assert page(first, slot).status_code == 404
        assert page(receipt).status_code == 404
        unknown = page(email("Never applied"))
        assert unknown.status_code == 404
        assert b"This item was not found." in unknown.content
        assert browser.get(f"{catalog}test/{uuid4()}/").status_code == 404
    # Once the email is deleted, none of its addresses leads to it.
    patch = [{"operation": "remove", "section": "content", "id": edits[2]["id"]}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    for old in edits:
        assert page(old).status_code == 404
        assert browser.get(f"{catalog}test/{old['id']}/").status_code == 404
    assert page(other).status_code == 200
    # Who may not edit emails learns nothing of them.
    staff = address("staff@example.org", roles=("staff",))
    patch = [{"operation": "add", "section": "login_rules", **staff}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    google[0]["email"] = "staff@example.org"
    browser, _ = signed_in()
    assert page(first).status_code == 403
    assert browser.get(f"{catalog}test/{first['id']}/").status_code == 403


def test_staff_cannot_read_or_edit_content(auth_service, google):
    """Staff's campaign reporting access does not imply configuration capability."""
    store = auth_service.store
    _, catalog, _ = setup(store)
    staff = address("staff@example.org", roles=("staff",))
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "login_rules", **staff}],
        ).state
        == "applied"
    )
    google[0]["email"] = "staff@example.org"
    browser, _ = signed_in()
    assert browser.get(catalog).status_code == 403
    assert post(browser, catalog + "page/welcome/", values(store)).status_code == 403


def test_empty_content_editor_can_start_from_the_default(auth_service, google):
    """An empty slot's editor pre-fills its default without creating a request."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    path = catalog + "page/welcome/"
    browser, _ = signed_in()
    requests = ConfigurationChangeRequest.objects.count()
    empty = browser.get(path)
    assert b"Start from the default text" in empty.content
    started = browser.get(path + "?start=default")
    assert started.status_code == 200
    assert b"Spend time in personal prayer" in started.content
    assert b"Start from the default text" not in started.content
    # The form posts to the clean path; a POST accepts no query string. The
    # tag's other attributes may come in any order.
    form = re.search(r'<form id="content-form"[^>]*>', started.content.decode())
    assert form and ' method="post"' in form.group(0)
    assert f' action="{path}"' in form.group(0)
    assert browser.get(path + "?start=other").status_code == 400
    assert browser.get(catalog + "?start=default").status_code == 400
    assert ConfigurationChangeRequest.objects.count() == requests
    email = browser.get(catalog + "email/reminder/?start=default")
    assert email.status_code == 200 and b"Complete your household" in email.content


def test_configured_content_editor_can_reset_to_the_default(auth_service, google):
    """A configured slot's reset only pre-fills; applying it replaces the text."""
    from parishkit.stewardship.accounts.content_defaults import default_data
    from parishkit.stewardship.accounts.content_forms import matches_default

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    path = catalog + "page/welcome/"
    browser, _ = signed_in()
    browser.get(path)
    mine = post(browser, path, values(store, html="<p>Mine</p>"))
    apply(store, post(browser, path, {"action": "confirm", "preview": token(mine)}))
    listing = browser.get(catalog).content.decode()
    assert "Family welcome</a> — Edited" in listing
    saved = browser.get(path)
    assert b"Reset to the default text" in saved.content
    assert b"Start from the default text" not in saved.content
    # Saved text, as saved: Preview changes waits for a change (#1330).
    assert b'data-require-change="base_digest"' in saved.content
    requests = ConfigurationChangeRequest.objects.count()
    reset = browser.get(path + "?start=default")
    assert reset.status_code == 200
    assert b"Spend time in personal prayer" in reset.content
    assert b"will replace the current text" in reset.content
    assert b"Reset to the default text" not in reset.content
    # The default filled in can be previewed as shown.
    assert b"data-require-change" not in reset.content
    assert ConfigurationChangeRequest.objects.count() == requests
    preview = post(
        browser,
        path,
        default_data("page", "welcome")
        | {"base_digest": store.active().digest, "action": "preview"},
    )
    assert preview.status_code == 200, preview.content
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    record = next(
        row
        for row in store.active().document()["sections"]["content"]
        if (row["values"]["kind"], row["values"]["slot"]) == ("page", "welcome")
    )
    assert matches_default(record["values"])
    assert "Family welcome</a> — Default text" in browser.get(catalog).content.decode()


def test_an_update_leaves_a_campaigns_untouched_emails_until_a_reset(
    auth_service, google
):
    """Emails stored before the defaults changed keep every word (#4071): when
    they are opened and when another text is saved. Only Reset to the default
    text, reviewed and applied, brings the new words, to that one email."""
    from parishkit.stewardship.accounts.content_defaults import (
        RETIRED_EMAILS,
        default_data,
        retired_data,
    )
    from parishkit.stewardship.web.content import prepare_content

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    planted = {}
    for slot in ("initial", "reminder", "confirmation"):
        email = RETIRED_EMAILS[slot][-1]
        prepared = prepare_content(email.html)
        planted[slot] = content(
            str(campaign.pk),
            kind="email",
            slot=slot,
            subject=email.subject,
            html=prepared.html,
            text=prepared.text,
        )
    patch = [
        {"operation": "add", "section": "content", **row} for row in planted.values()
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"

    def stored():
        """Each email's words in the configuration that mail is sent from."""
        rows = SystemConfiguration.objects.get().active_configuration.content_versions
        return {
            row.slot: (row.subject, row.html, row.text)
            for row in rows.filter(kind="email")
        }

    before = stored()
    assert before == {
        slot: tuple(row["values"][name] for name in ("subject", "html", "text"))
        for slot, row in planted.items()
    }
    browser, _ = signed_in()
    listing = browser.get(catalog + EMAILS).content.decode()
    assert "Edited" not in re.sub(r"<script.*?</script>", "", listing, flags=re.S)
    confirmation = catalog + "email/confirmation/"
    paths = {
        slot: f"{catalog}email/{slot}/{planted[slot]['id']}/"
        for slot in ("initial", "reminder")
    } | {"confirmation": confirmation}
    for slot, path in paths.items():
        opened = unescape(browser.get(path).content.decode())
        old = "If anything needs" if slot == "confirmation" else "If the link above"
        assert old in opened and "forward this email" not in opened
        assert "To change an answer" not in opened
    welcome = catalog + "page/welcome/"
    mine = post(browser, welcome, values(store, html="<p>Mine</p>"))
    apply(store, post(browser, welcome, {"action": "confirm", "preview": token(mine)}))
    assert stored() == before

    # The editor fills in today's default; nothing changes before Apply.
    reset = unescape(browser.get(confirmation + "?start=default").content.decode())
    assert "To change an answer, open the link" in reset
    assert stored() == before
    preview = post(
        browser,
        confirmation,
        default_data("email", "confirmation")
        | {"base_digest": store.active().digest, "action": "preview"},
    )
    assert preview.status_code == 200, preview.content
    # The review shows the old words beside the new ones.
    review = unescape(preview.content.decode())
    assert "If anything needs to change" in review and "To change an answer" in review
    apply(
        store,
        post(browser, confirmation, {"action": "confirm", "preview": token(preview)}),
    )
    after = stored()
    assert "To change an answer, open the link" in after.pop("confirmation")[1]
    del before["confirmation"]
    assert after == before
    assert len(retired_data("email", "confirmation")) == 2


def test_removing_a_scheduled_template_explains_the_fix_inline(auth_service, google):
    """The refusal names the schedule problem and its fix, for the review
    dialog to show (#750), and records nothing."""
    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    row = content(str(campaign.pk), kind="email", slot="initial")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **row},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": schedule["id"],
                    "values": {
                        "template_version": row["id"],
                        "subject": row["values"]["subject"],
                    },
                },
            ],
        ).state
        == "applied"
    )
    browser, _ = signed_in()
    path = catalog + "email/initial/" + row["id"] + "/"
    # The editor already knows: Delete this email is drawn unavailable, naming
    # the schedule that sends it (#563).
    offered, reason = removal(browser.get(path).content.decode())
    assert not offered
    assert reason.startswith("Scheduled mail still sends this email (")
    assert "under Dates and mail schedules first" in reason
    requests = ConfigurationChangeRequest.objects.count()
    refused = post(browser, path, values(store, subject="Invitation", clear="on"))
    assert refused.status_code == 400
    refusal = refused.json()["refusal"]
    assert "used by a mail schedule, so it can't be removed" in refusal["message"]
    assert refusal["link"]["url"] == "/admin/campaign/schedules/"
    assert ConfigurationChangeRequest.objects.count() == requests


def test_preview_changes_answers_the_review_dialog(auth_service, google, monkeypatch):
    """Preview changes (#750) answers the review dialog's fragment, not a
    page: the fictional sample, the signed preview Apply posts back, and
    the status line's start. A refusal of the values is the editor again
    (400) with its error summary; an unchanged Preview is a refusal for the
    dialog; a removal is accepted without the greyed, unsent subject (#563
    item 6). Nothing is recorded until Apply. The campaign wizard, which
    saves the editor directly (#1404 PR 4b), does not apply here."""
    from parishkit.stewardship.accounts import campaign_wizard

    monkeypatch.setattr(campaign_wizard, "shown", lambda *_, **__: False)
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    browser, _ = signed_in()
    path = catalog + "page/welcome/"
    editor = browser.get(path).content.decode()
    assert 'data-review-open="content-review"' in editor
    assert 'data-review-return="/admin/campaign/content/?tab=form"' in editor
    assert 'data-review-return-focus="content-page-welcome"' in editor
    # Nothing is saved yet, so there is nothing to remove.
    assert 'id="content-remove-form"' not in editor
    requests = ConfigurationChangeRequest.objects.count()
    review = post(browser, path, values(store, html="<p>Welcome</p>"))
    assert review.status_code == 200
    body = review.content.decode()
    assert '<div data-review-answer data-review-done="Family welcome changed.">' in body
    assert "Fictional sample preview" in body and "<p>Welcome</p>" in body
    assert "<h1" not in body and "<nav" not in body
    # Its one form is its own Apply ({% reviewapply %}).
    assert body.count("<form") == 1 and "data-review-apply-form" in body
    assert "data-review-preview" in body and token(review)
    refused = post(browser, path, values(store, html="<p>{{ unknown_name }}</p>"))
    assert refused.status_code == 400
    page = refused.content.decode()
    assert 'id="content-form"' in page and "data-error-summary" in page
    assert ConfigurationChangeRequest.objects.count() == requests
    apply(store, post(browser, path, {"action": "confirm", "preview": token(review)}))
    unchanged = post(browser, path, values(store, html="<p>Welcome</p>"))
    assert unchanged.status_code == 400
    assert unchanged.json()["refusal"]["message"] == "No content has changed."
    row = content(str(campaign.pk), kind="email", slot="reminder")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **row}],
        ).state
        == "applied"
    )
    revision = catalog + "email/reminder/" + row["id"] + "/"
    assert removal(browser.get(revision).content.decode()) == (True, "")
    gone = {"base_digest": store.active().digest, "action": "preview", "clear": "on"}
    removed = post(browser, revision, gone)
    assert removed.status_code == 200, removed.content
    # It says what goes and what its button does, and changes nothing else:
    # the campaign banner choice, which it does not post, stays (#3268).
    assert b'data-review-accept="Delete"' in removed.content
    assert b"Deleting removes the email" in removed.content
    # Applying the removal needs no subject either, and takes the text away.
    apply(
        store, post(browser, revision, {"action": "confirm", "preview": token(removed)})
    )
    assert not (
        SystemConfiguration.objects.get()
        .active_configuration.content_versions.filter(kind="email", slot="reminder")
        .exists()
    )
    artwork = Campaign.objects.get().active_configuration.values.get("artwork", {})
    assert "reminder" not in artwork.get("hide_banner", [])


def test_stale_content_form_says_to_reload(auth_service, google):
    """An editor posted against an older configuration explains the reload."""
    store = auth_service.store
    _, catalog, _ = setup(store)
    browser, _ = signed_in()
    path = catalog + "page/welcome/"
    browser.get(path)
    stale = post(browser, path, values(store) | {"base_digest": "0" * 64})
    assert stale.status_code == 409
    assert "another tab" in stale.json()["refusal"]["message"]


def test_plain_text_preview_is_generated_by_the_server_for_admins(auth_service, google):
    """The editors' preview uses the server generator; nothing else is accepted."""
    browser, _ = signed_in()
    path = "/admin/content/plain-text"
    session = PortalSession.objects.get(revoked_at__isnull=True)
    response = post(
        browser, path, {"html": '<p>Hi <a href="https://example.org/">there</a></p>'}
    )
    assert response.status_code == 200, response.content
    assert response.json() == {
        "html": '<p>Hi <a href="https://example.org/" rel="noopener noreferrer">'
        "there</a></p>",
        "visual": '<p>Hi <a href="https://example.org/" rel="noopener noreferrer">'
        "there</a></p>",
        "text": "Hi there: https://example.org/",
        "removed": [],
    }
    # The live visual editor redraws only from the sanitized HTML and reports
    # what was removed; the raw source is never echoed back.
    unsafe = post(
        browser, path, {"html": '<script>x()</script><p onclick="y()">Hello</p>'}
    ).json()
    assert unsafe == {
        "html": "<p>Hello</p>",
        "visual": "<p>Hello</p>",
        "text": "Hello",
        "removed": ["<script> element and its content", "onclick attribute"],
    }
    # Oversized source is refused like any other bounded content.
    assert post(browser, path, {"html": "x" * (128 * 1024 + 1)}).status_code == 400
    # Live previews fire while an Admin types; they never renew the idle session.
    assert (
        PortalSession.objects.get(pk=session.pk).last_activity_at
        == session.last_activity_at
    )
    assert response["Cache-Control"] == "no-store"
    assert post(browser, path, {"html": "x", "other": "y"}).status_code == 400
    assert browser.get(path).status_code == 405
    # A signed-out browser (or a missing CSRF token) is refused.
    assert Client(enforce_csrf_checks=True).post(path, {"html": "x"}).status_code in {
        403,
        302,
    }


def test_confirmation_editor_folds_a_retired_closing_note(
    auth_service, google, monkeypatch
):
    """An applied closing note (#260) opens inside the email; saving keeps it."""
    from parishkit.stewardship.accounts import content_schema

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    email = content(str(campaign.pk), kind="email", slot="confirmation")
    note = content(
        str(campaign.pk),
        slot="submission_confirmation",
        html="<p>Call the office.</p>",
        text="Call the office.",
    )
    # Plant the note as a configuration applied before #260 carried it.
    with monkeypatch.context() as patched:
        patched.setattr(content_schema, "RETIRED", None)
        assert (
            change(
                store,
                store.active(),
                uuid4(),
                [
                    {"operation": "add", "section": "content", **email},
                    {"operation": "add", "section": "content", **note},
                ],
            ).state
            == "applied"
        )
    browser, _ = signed_in()
    body = browser.get(catalog + EMAILS).content.decode()
    assert "closing note" not in body and "submission_confirmation" not in body
    assert browser.get(catalog + "page/submission_confirmation/").status_code != 200
    path = catalog + "email/confirmation/"
    shown = browser.get(path).content.decode()
    assert "Call the office." in shown
    # Previewing it as shown saves the fold, so it does not wait for an
    # edit (#1330).
    assert "data-require-change" not in shown
    # Saving the email exactly as shown folds the note into its body.
    html = email["values"]["html"] + note["values"]["html"]
    preview = post(
        browser,
        path,
        values(store, subject=email["values"]["subject"], html=html),
    )
    assert preview.status_code == 200
    # "Before" (email plus note) and "after" (folded email) each say it once.
    assert preview.content.decode().count("Call the office.") == 4
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    assert not rows.filter(slot="submission_confirmation").exists()
    folded = rows.get(kind="email", slot="confirmation")
    assert folded.html == html
    assert folded.text == "Welcome to {{ parish_name }}.\n\nCall the office."


def plant(store, monkeypatch, *records):
    """Apply records as a configuration from before #260 could carry them."""
    from parishkit.stewardship.accounts import content_schema

    with monkeypatch.context() as patched:
        patched.setattr(content_schema, "RETIRED", None)
        patch = [{"operation": "add", "section": "content", **row} for row in records]
        assert change(store, store.active(), uuid4(), patch).state == "applied"


def closing_note(campaign):
    """One retired receipt closing note with distinctive text."""
    return content(
        str(campaign.pk),
        slot="submission_confirmation",
        html="<p>Call the office.</p>",
        text="Call the office.",
    )


def test_confirmation_reset_to_default_removes_a_retired_closing_note(
    auth_service, google, monkeypatch
):
    """Resetting shows the note only in "before" and removes it on apply."""
    from parishkit.stewardship.accounts.content_defaults import default_data
    from parishkit.stewardship.accounts.content_forms import matches_default

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    email = content(str(campaign.pk), kind="email", slot="confirmation")
    plant(store, monkeypatch, email, closing_note(campaign))
    browser, _ = signed_in()
    path = catalog + "email/confirmation/"
    editor = browser.get(path + "?start=default").content.decode()
    assert "Call the office." not in editor
    default = default_data("email", "confirmation")
    preview = post(
        browser,
        path,
        values(store, subject=default["subject"], html=default["html"]),
    )
    assert preview.status_code == 200
    # Only "before" (today's receipt, HTML and text) still carries the note.
    assert preview.content.decode().count("Call the office.") == 2
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    assert not rows.filter(slot="submission_confirmation").exists()
    saved = rows.get(kind="email", slot="confirmation")
    assert matches_default(
        {
            "campaign_id": str(campaign.pk),
            "kind": "email",
            "slot": "confirmation",
            "subject": saved.subject,
            "html": saved.html,
            "text": saved.text,
        }
    )


def test_closing_note_without_confirmation_email_is_listed_and_folded(
    auth_service, google, monkeypatch
):
    """A note alone shows as the built-in email plus note, and folds on save."""
    from parishkit.stewardship.jobs.receipt_content import ReceiptTemplate

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    plant(store, monkeypatch, closing_note(campaign))
    browser, _ = signed_in()
    body = browser.get(catalog + EMAILS).content.decode()
    confirmation = body.split(">Confirmation email<", 1)[1].split("</section>", 1)[0]
    fallback = ReceiptTemplate()
    assert fallback.subject in confirmation
    assert "Nothing is saved yet." not in confirmation
    path = catalog + "email/confirmation/"
    editor = browser.get(path)
    assert "Call the office." in editor.content.decode()
    # Saved text is offered a reset, not a fresh start from the default.
    assert editor.context["saved"]
    html = fallback.html + "<p>Call the office.</p>"
    preview = post(browser, path, values(store, subject=fallback.subject, html=html))
    assert preview.status_code == 200
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    assert not rows.filter(slot="submission_confirmation").exists()
    saved = rows.get(kind="email", slot="confirmation")
    assert (saved.subject, saved.html) == (fallback.subject, html)


def plant_stale(store, monkeypatch, *records):
    """Apply records as if saved before a sanitizer change (#832).

    Today's content rules refuse non-canonical HTML only for authored records,
    so patching them off for one change stands in for an older sanitizer.
    """
    from parishkit.stewardship.accounts import content_schema
    from parishkit.stewardship.web.content import SafeContent

    with monkeypatch.context() as patched:
        patched.setattr(
            content_schema,
            "prepare_content",
            lambda html, text=None: SafeContent(html, text),
        )
        patch = [{"operation": "add", "section": "content", **row} for row in records]
        assert change(store, store.active(), uuid4(), patch).state == "applied"


def test_stale_saved_content_is_flagged_and_resaves_without_an_edit(
    auth_service, google, monkeypatch
):
    """The list and editor say re-save; previewing the unchanged form cleans it."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    stale = "<p>Welcome to {{ parish_name }}.</p><!-- old note -->"
    page = content(str(campaign.pk), html=stale)
    email = content(
        str(campaign.pk),
        kind="email",
        slot="initial",
        html='<p onclick="x()">Hi {{ family_code }} {{ family_url }}</p>',
        text="Hi {{ family_code }} {{ family_url }}",
    )
    plant_stale(store, monkeypatch, page, email)
    browser, _ = signed_in()
    pages = browser.get(catalog).content.decode()
    emails = browser.get(catalog + EMAILS).content.decode()
    welcome = pages.split(">Family welcome</a>", 1)[1].split("</li>", 1)[0]
    assert "Re-save recommended" in welcome
    assert pages.count("Re-save recommended") == 1
    assert emails.count("Re-save recommended") == 1
    path = catalog + "page/welcome/"
    editor = browser.get(path)
    assert editor.context["stale"].removed == ("HTML comments",)
    assert "removed whenever it is shown or sent: HTML comments." in (
        editor.content.decode()
    )
    assert "changes nothing that Families see" in editor.content.decode()
    # A re-save needs no edit, so Preview changes does not wait (#1330).
    assert b"data-require-change" not in editor.content
    email_editor = browser.get(catalog + "email/initial/" + email["id"] + "/")
    assert email_editor.context["stale"].removed == ("onclick attribute",)
    # Posting the saved text unchanged is enough: the form stores it cleaned.
    preview = post(browser, path, values(store, html=stale))
    assert preview.status_code == 200
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    assert rows.get(kind="page", slot="welcome").html == (
        "<p>Welcome to {{ parish_name }}.</p>"
    )
    assert browser.get(path).context["stale"] is None
    pages = browser.get(catalog).content.decode()
    assert "Re-save recommended" not in pages


def test_clean_saved_content_is_not_flagged(auth_service, google, monkeypatch):
    """Content already in today's cleaned form shows no re-save notice."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    plant(store, monkeypatch, content(str(campaign.pk)))
    browser, _ = signed_in()
    assert "Re-save recommended" not in browser.get(catalog).content.decode()
    editor = browser.get(catalog + "page/welcome/")
    assert editor.context["stale"] is None
    assert b"data-resave-notice" not in editor.content
    # A default being started is not the saved text, so it is never flagged.
    assert browser.get(catalog + "page/welcome/?start=default").context["stale"] is None


def test_family_email_that_lost_its_code_is_flagged_and_refused(
    auth_service, google, monkeypatch
):
    """A code only in removed markup can't be sent; the re-save says why."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    stale = "<p>Open {{ family_url }}</p><!-- {{ family_code }} -->"
    email = content(
        str(campaign.pk),
        kind="email",
        slot="initial",
        html=stale,
        text="Open {{ family_url }} {{ family_code }}",
    )
    plant_stale(store, monkeypatch, email)
    browser, _ = signed_in()
    listing = browser.get(catalog + EMAILS).content.decode()
    assert "Can't be sent until fixed" in listing
    assert "Re-save recommended" not in listing
    path = catalog + "email/initial/" + email["id"] + "/"
    editor = browser.get(path)
    assert editor.context["stale"].blocked
    body = editor.content.decode()
    assert "{{ family_code }} is only inside that markup" in body
    assert "changes nothing that Families see" not in body
    # Re-saving unchanged is refused, and the notice stays to explain why.
    refused = post(
        browser,
        path,
        values(
            store,
            subject=email["values"]["subject"],
            html=stale,
            generate_text="",
            text=email["values"]["text"],
        ),
    )
    assert refused.status_code == 400
    assert "{{ family_code }}" in refused.content.decode()
    assert refused.context["stale"].blocked


def test_folded_confirmation_with_a_stale_note_resaves_clean(
    auth_service, google, monkeypatch
):
    """The list and editor check the folded receipt; a re-save drops the note."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    email = content(
        str(campaign.pk),
        kind="email",
        slot="confirmation",
        html="<p>Thanks.</p>",
        text="Thanks.",
    )
    note = content(
        str(campaign.pk),
        slot="submission_confirmation",
        html="<p>Call.</p><!-- x -->",
        text="Call.",
    )
    with monkeypatch.context() as patched:
        from parishkit.stewardship.accounts import content_schema

        patched.setattr(content_schema, "RETIRED", None)
        plant_stale(store, patched, email, note)
    browser, _ = signed_in()
    confirmation = (
        browser.get(catalog + EMAILS)
        .content.decode()
        .split(">Confirmation email<", 1)[1]
        .split("</section>", 1)[0]
    )
    assert "Re-save recommended" in confirmation
    path = catalog + "email/confirmation/"
    editor = browser.get(path)
    assert editor.context["stale"].removed == ("HTML comments",)
    preview = post(
        browser,
        path,
        values(
            store,
            subject=email["values"]["subject"],
            html=editor.context["form"]["html"].value(),
        ),
    )
    assert preview.status_code == 200
    apply(store, post(browser, path, {"action": "confirm", "preview": token(preview)}))
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    assert not rows.filter(slot="submission_confirmation").exists()
    assert rows.get(kind="email", slot="confirmation").html == (
        "<p>Thanks.</p><p>Call.</p>"
    )
    assert browser.get(path).context["stale"] is None


def test_catalog_lists_who_sends_each_email_and_offers_delete_when_unused(
    auth_service, google
):
    """The invitation sent by a schedule names it; an unused one offers Delete.

    Two invitation emails share a subject and were written in one change,
    so the later by ID reads "(copy 2)" (#3421), never the start of an ID
    (#446 showed one).
    """
    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    used = content(str(campaign.pk), kind="email", slot="initial", subject="Same")
    spare = content(str(campaign.pk), kind="email", slot="initial", subject="Same")
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **used},
                {"operation": "add", "section": "content", **spare},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": schedule["id"],
                    "values": {"template_version": used["id"], "subject": "Same"},
                },
            ],
        ).state
        == "applied"
    )
    browser, _ = signed_in()
    page = unescape(browser.get(catalog + EMAILS).content.decode())

    def row(identifier):
        """The table row whose Edit opens ``identifier``'s editor."""
        at = page.index(f"/email/initial/{identifier}/")
        return page[page.rindex("<tr", 0, at) : page.index("</tr>", at)]

    rows = {identifier: row(identifier) for identifier in (used["id"], spare["id"])}
    first, later = sorted((used, spare), key=lambda row: row["id"])
    names = {first["id"]: "Same", later["id"]: "Same (copy 2)"}
    assert f"({used['id'][:8]})" not in page and f"({spare['id'][:8]})" not in page
    assert '<span class="help">(copy 2)</span>' in rows[later["id"]]
    assert f'action="{DELETE}"' in page
    assert f'value="{store.active().digest}"' in page
    # The schedule that sends it, with its date and time.
    assert re.search(
        r'content-send">Initial invitation, <time datetime="[^"]+Z?"', rows[used["id"]]
    )
    assert f'aria-label="Edit {names[used["id"]]}"' in rows[used["id"]]
    assert "Delete Same" not in rows[used["id"]]
    assert "data-select-row" not in rows[used["id"]]
    assert "No schedule" in rows[spare["id"]]
    assert f'aria-label="Delete {names[spare["id"]]}"' in rows[spare["id"]]
    assert f'name="revision_id" value="{spare["id"]}"' in rows[spare["id"]]
    assert "#id_clear" not in page


def added(store, campaign, *rows, schedule=None, sent=None):
    """Apply ``rows`` as this campaign's emails; ``schedule`` then sends ``sent``."""
    patch = [{"operation": "add", "section": "content", **row} for row in rows]
    if schedule is not None:
        patch.append(
            {
                "operation": "update",
                "section": "schedules",
                "id": schedule["id"],
                "values": {
                    "template_version": sent["id"],
                    "subject": sent["values"]["subject"],
                },
            }
        )
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def catalog_names(browser, catalog, *records):
    """Each record's name on Pages and emails, as its Edit control reads it."""
    page = unescape(browser.get(catalog + EMAILS).content.decode())
    names = {}
    for row in records:
        at = page.index(f"/email/reminder/{row['id']}/")
        cell = page[page.rindex("<tr", 0, at) : page.index("</tr>", at)]
        names[row["id"]] = re.search(r'aria-label="Edit ([^"]*)"', cell)[1]
    return names


def test_copies_keep_their_writing_order_through_edits_and_deletes(
    auth_service, google
):
    """Same-subject emails are numbered in the order they were written (#3421).

    Their IDs are made to sort backwards, so only the history can give this
    order. Editing the first saves it under a new ID, yet it keeps its place
    and its plain name; deleting the second moves only the third down to
    "(copy 2)".
    """
    store = auth_service.store
    campaign, catalog, _schedule = setup(store)
    owner = str(campaign.pk)
    first, second, third = sorted(
        (
            content(owner, kind="email", slot="reminder", subject="Same")
            for _ in range(3)
        ),
        key=lambda row: row["id"],
        reverse=True,
    )
    for row in (first, second, third):
        added(store, campaign, row)
    browser, _ = signed_in()
    assert catalog_names(browser, catalog, first, second, third) == {
        first["id"]: "Same",
        second["id"]: "Same (copy 2)",
        third["id"]: "Same (copy 3)",
    }
    access = " {{ family_code }} {{ family_url }}"
    edited = content(
        owner,
        kind="email",
        slot="reminder",
        subject="Same",
        html=f"<p>Edited.{access}</p>",
        text=f"Edited.{access}",
    )
    patch = [
        {"operation": "remove", "section": "content", "id": first["id"]},
        {"operation": "add", "section": "content", **edited},
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    assert catalog_names(browser, catalog, edited, second, third) == {
        edited["id"]: "Same",
        second["id"]: "Same (copy 2)",
        third["id"]: "Same (copy 3)",
    }
    patch = [{"operation": "remove", "section": "content", "id": second["id"]}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    assert catalog_names(browser, catalog, edited, third) == {
        edited["id"]: "Same",
        third["id"]: "Same (copy 2)",
    }
    # The read-only history names them alike, from the campaign's own version.
    history = retained_content(auth_service, campaign.pk)
    assert history["version"].digest == store.active().digest
    shown = {row["id"]: row["subject"] for row in history["entries"]}
    assert shown[edited["id"]] == "Same"
    assert shown[third["id"]] == "Same (copy 2)"
    # The Pages and emails rows are listed in that order too.
    page = browser.get(catalog + EMAILS).content.decode()
    assert page.index(edited["id"]) < page.index(third["id"])


def test_changing_a_subject_renumbers_the_emails_that_share_it(auth_service, google):
    """An edit keeps an email's place, so a new subject can renumber (#3421).

    The older of two emails takes the newer one's subject: it was written
    first, so it reads the subject alone and the untouched email becomes
    "(copy 2)". Taking its own subject back restores both names.
    """
    store = auth_service.store
    campaign, catalog, _schedule = setup(store)
    owner = str(campaign.pk)

    def email(subject):
        """One new revision of a reminder email."""
        return content(owner, kind="email", slot="reminder", subject=subject)

    older, newer = email("Other"), email("Same")
    added(store, campaign, older)
    added(store, campaign, newer)
    browser, _ = signed_in()
    for subject, names in (("Same", ("Same", "Same (copy 2)")), ("Other", None)):
        edited = email(subject)
        patch = [
            {"operation": "remove", "section": "content", "id": older["id"]},
            {"operation": "add", "section": "content", **edited},
        ]
        assert change(store, store.active(), uuid4(), patch).state == "applied"
        older = edited
        assert catalog_names(browser, catalog, older, newer) == dict(
            zip((older["id"], newer["id"]), names or ("Other", "Same"), strict=True)
        )


def saved_emails():
    """The applied configuration's email revision IDs."""
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    return {str(row.record_id) for row in rows.filter(kind="email")}


def test_delete_removes_the_chosen_unused_emails_in_one_change(auth_service, google):
    """Delete selected removes both unused emails and keeps the sent one.

    The dialog's post is recorded at once as one change whose status page
    leads back to Pages and emails (#879).
    """
    store = auth_service.store
    campaign, _catalog, schedule = setup(store)
    owner = str(campaign.pk)
    used = content(owner, kind="email", slot="initial", subject="Sent")
    spare = content(owner, kind="email", slot="initial", subject="Spare")
    reminder = content(owner, kind="email", slot="reminder", subject="Spare too")
    added(store, campaign, used, spare, reminder, schedule=schedule, sent=used)
    browser, _ = signed_in()
    before = ConfigurationChangeRequest.objects.count()
    accepted = browser.post(
        DELETE,
        {
            "csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value,
            "base_digest": store.active().digest,
            "revision_id": [spare["id"], reminder["id"]],
        },
    )
    assert accepted.status_code == 302, accepted.content
    assert accepted["Location"].startswith("/admin/changes/")
    assert ConfigurationChangeRequest.objects.count() == before + 1
    apply(store, accepted)
    emails = saved_emails()
    assert used["id"] in emails
    assert spare["id"] not in emails and reminder["id"] not in emails
    status = unescape(browser.get(accepted["Location"]).content.decode())
    assert "Return to Pages and emails" in status


def test_delete_refuses_a_sent_email_the_confirmation_or_a_bad_post(
    auth_service, google
):
    """Each refusal says why and records nothing, even beside a valid choice."""
    store = auth_service.store
    campaign, _catalog, schedule = setup(store)
    owner = str(campaign.pk)
    used = content(owner, kind="email", slot="initial", subject="Sent")
    spare = content(owner, kind="email", slot="initial", subject="Spare")
    confirmation = content(owner, kind="email", slot="confirmation")
    added(store, campaign, used, spare, confirmation, schedule=schedule, sent=used)
    browser, _ = signed_in()
    before = ConfigurationChangeRequest.objects.count()
    digest = store.active().digest

    def refused(values, status=400):
        """Post ``values``; return the refusal's message."""
        response = post(browser, DELETE, values)
        assert response.status_code == status, response.content
        return json.loads(response.content)["refusal"]["message"]

    sent = refused({"base_digest": digest, "revision_id": [spare["id"], used["id"]]})
    assert "used by a mail schedule" in sent
    assert "no longer one that can be deleted" in refused(
        {"base_digest": digest, "revision_id": confirmation["id"]}
    )
    assert "no longer one that can be deleted" in refused(
        {"base_digest": digest, "revision_id": str(uuid4())}
    )
    assert "more than once" in refused(
        {"base_digest": digest, "revision_id": [spare["id"], spare["id"]]}
    )
    assert "at least one" in refused({"base_digest": digest})
    assert "did not expect" in refused(
        {"base_digest": digest, "revision_id": spare["id"], "action": "confirm"}
    )
    refused({"base_digest": "b" * 64, "revision_id": spare["id"]}, status=409)
    assert ConfigurationChangeRequest.objects.count() == before
    assert {used["id"], spare["id"]} <= saved_emails()
    # The address answers only the dialog's POST.
    assert browser.get(DELETE).status_code == 405


def assert_lacks_capability(browser, response):
    """``response`` refuses a signed-in user's missing capability (#879).

    A post whose session has ended is refused with 403 too, but with the
    "Your sign-in has ended" refusal, which links to the sign-in page. A
    capability refusal is the role refusal (#1924), which links to Admin home
    instead, and the same browser still opens the Admin home page, so its
    session is live.
    """
    assert response.status_code == 403, response.content
    body = json.loads(response.content)
    assert [error["code"] for error in body["errors"]] == ["denied"]
    assert "sign-in has ended" not in json.dumps(body)
    assert ((body.get("refusal") or {}).get("link") or {}).get("url") != "/admin/login"
    assert browser.get("/admin/").status_code == 200


def test_delete_needs_the_csrf_token_and_configure(auth_service, google):
    """Without the CSRF token, or signed in as Staff, nothing is recorded (#879)."""
    store = auth_service.store
    campaign, _catalog, _schedule = setup(store)
    spare = content(str(campaign.pk), kind="email", slot="initial", subject="Spare")
    staff = address("staff@example.org", roles=("staff",))
    added(store, campaign, spare)
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "login_rules", **staff}],
        ).state
        == "applied"
    )
    values = {"base_digest": store.active().digest, "revision_id": spare["id"]}
    before = ConfigurationChangeRequest.objects.count()
    browser, _ = signed_in()
    assert browser.post(DELETE, values).status_code == 403
    # Staff sign in from their own Google account, so the Administrator's
    # session stays signed in for the accepted post below.
    google[0].update(sub="synthetic-staff-subject", email="staff@example.org")
    staff_browser, _ = signed_in()
    assert_lacks_capability(staff_browser, post(staff_browser, DELETE, values))
    assert ConfigurationChangeRequest.objects.count() == before
    assert spare["id"] in saved_emails()
    # The same post with the token, from the Administrator, is accepted, so
    # the refusals above came from the missing token and capability alone.
    accepted = post(browser, DELETE, values)
    assert accepted.status_code == 302, accepted.content


def test_delete_is_refused_while_campaign_work_holds_changes(auth_service, google):
    """A held campaign refuses the dialog's Delete and keeps the email (#879)."""
    store = auth_service.store
    campaign, _catalog, _schedule = setup(store)
    spare = content(str(campaign.pk), kind="email", slot="initial", subject="Spare")
    added(store, campaign, spare)
    # Purge preparation holds every content change. Reserving a real gate
    # needs the exclusive maintenance window, so seed the row past its guard.
    with unguarded():
        gate = CampaignWorkGate.objects.create(
            campaign=campaign, request_id=uuid4(), initiated_by_id=uuid4()
        )
    browser, _ = signed_in()
    before = ConfigurationChangeRequest.objects.count()
    response = post(
        browser,
        DELETE,
        {"base_digest": store.active().digest, "revision_id": spare["id"]},
    )
    assert response.status_code == 409, response.content
    refusal = json.loads(response.content)["refusal"]["message"]
    assert "can't be edited right now" in refusal
    assert ConfigurationChangeRequest.objects.count() == before
    assert spare["id"] in saved_emails()
    # Once the hold is gone, the same post is accepted: the hold alone refused.
    with unguarded():
        gate.delete()
    accepted = post(
        browser,
        DELETE,
        {"base_digest": store.active().digest, "revision_id": spare["id"]},
    )
    assert accepted.status_code == 302, accepted.content


def test_archived_campaign_refuses_every_editor_request(auth_service, google):
    """An archived current campaign's editor pages and saves are refused (#1255).

    Each answers 409 with the menu's own reason (ui-conventions,
    "Unavailable menu pages"), not the held message that says to try again
    later, and nothing is requested.
    """
    from django.db import connection

    from parishkit.stewardship.accounts import admin_navigation as navigation

    store = auth_service.store
    campaign, catalog, _ = setup(store)
    spare = content(str(campaign.pk), kind="email", slot="initial", subject="Spare")
    added(store, campaign, spare)
    editor = catalog + "page/welcome/"
    revision = catalog + f"email/initial/{spare['id']}/"
    browser, _ = signed_in()
    assert browser.get(editor).status_code == 200
    with unguarded(), connection.cursor() as cursor:
        cursor.execute("UPDATE public.stewardship_campaign SET state='archived'")
    before = ConfigurationChangeRequest.objects.count()
    page = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
    for path in (catalog, editor, revision):
        response = browser.get(path, **page)
        body = response.content.decode()
        assert response.status_code == 409, (path, body)
        assert f"{navigation.ARCHIVED}." in body, path
        assert "Try again later" not in body, path
    for path, data in (
        (editor, values(store, html="<p>Archived</p>")),
        (DELETE, {"base_digest": store.active().digest, "revision_id": spare["id"]}),
    ):
        response = post(browser, path, data)
        assert response.status_code == 409, (path, response.content)
        refusal = json.loads(response.content)["refusal"]["message"]
        assert refusal == f"{navigation.ARCHIVED}.", path
    assert ConfigurationChangeRequest.objects.count() == before
    assert spare["id"] in saved_emails()


def test_each_tab_draws_its_own_list(auth_service, google):
    """``?tab=`` opens one of the three; an unknown one is the first, and any other
    parameter is refused. The texts outside the form say when Families see them."""
    store = auth_service.store
    _campaign, catalog, _ = setup(store)
    browser, _ = signed_in()
    drawn = {
        tab: browser.get(f"{catalog}?tab={tab}").content.decode()
        for tab in ("form", "outside", "emails", "other")
    }
    marks = {
        "form": 'id="family-pages"',
        "outside": 'id="content-page-login_help"',
        "emails": 'id="email-templates"',
    }
    for tab, page in drawn.items():
        shown = {name for name, mark in marks.items() if mark in page}
        assert shown == {"form" if tab == "other" else tab}
        assert 'data-refresh-url="' not in page or (
            f'data-refresh-url="{catalog}?tab={"form" if tab == "other" else tab}"'
            in page
        )
    assert "When a link or a code isn&#x27;t accepted." in drawn["outside"]
    assert browser.get(catalog + "?tab=emails&page=2").status_code == 400
    editor = browser.get(catalog + "page/login_help/").content.decode()
    assert f'<a href="{catalog}?tab=outside">Pages and emails</a>' in editor


def test_the_review_says_when_the_plain_text_stays(auth_service, google):
    """Written by hand and not changed with the email's text (#4400): the message
    after Apply adds one sentence, and Change status says it too. Changed in the
    same save, or with only the subject changed, nothing is said."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    hand = "By hand: {{ family_code }} {{ family_url }}"
    row = content(str(campaign.pk), kind="email", slot="initial", text=hand)
    rows = [{"operation": "add", "section": "content", **row}]
    assert change(store, store.active(), uuid4(), rows).state == "applied"
    browser, _ = signed_in()
    path = f"{catalog}email/initial/{row['id']}/"
    said = "The plain text didn't change."
    edit = {
        "subject": row["values"]["subject"],
        "html": "<p>On Sunday {{ family_code }} {{ family_url }}</p>",
        "generate_text": "",
        "text": hand,
    }

    def done(**changes):
        """The preview, and the start of its message."""
        preview = post(browser, path, values(store, **(edit | changes)))
        assert preview.status_code == 200, preview.content
        [found] = re.findall(r'data-review-done="([^"]*)"', preview.content.decode())
        return preview, unescape(found)

    changed = "Initial invitation changed."
    assert done(text=hand + " now")[1] == changed
    assert done(subject="Other", html=row["values"]["html"])[1] == changed
    preview, words = done()
    assert words == f"{changed} {said}"
    accepted = post(browser, path, {"action": "confirm", "preview": token(preview)})
    apply(store, accepted)
    status = unescape(browser.get(accepted["Location"]).content.decode())
    assert f"<p data-change-plain-text>{said}</p>" in status
