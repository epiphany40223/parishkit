"""Pages and emails, the No-reminders WorkGroup and Campaign images by ``pk-admin``.

#2780 retires ``content list``/``show``/``history``/``preview``/``confirm``,
``workgroup show``/``preview``/``confirm`` and ``artwork show``/
``remove-preview``/``remove``. Each page's whole flow works through the
generic interface (#2779), proved here end to end on the restricted web
login: a page's and an email's text changed through the content editor
(saved directly inside the campaign wizard, reviewed and applied on a live
campaign), unused emails deleted from Pages and emails (destructive, so
``--yes``), Content history and a retained revision read, the No-reminders
WorkGroup named through its review and Apply, and a Campaign image removed
through its review and Apply. Process admission is replaced by the test's
own Django assembly; everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.models import Campaign

from ..content_factory import content
from .admin_cli_helpers.generic import form
from .auth_builders import signed_in
from .campaign_builders import add_draft
from .test_admin_generic_campaign_postgresql import (
    applied,
    apply,
    generic,
    requests,
    reviewed,
    saved_directly,
)
from .test_admin_generic_postgresql import page_out
from .test_artwork_views_postgresql import artwork, image, media, select  # noqa: F401
from .test_artwork_views_postgresql import draft as artwork_draft
from .test_campaign_views_postgresql import apply as page_apply
from .test_content_views_postgresql import added
from .test_live_end_date_postgresql import live

pytestmark = pytest.mark.django_db(transaction=True)


def emails(store):
    """A current draft whose first schedule sends one invitation, and an
    unused one: ``(campaign, sent, spare)``, the emails as content rows."""
    result, _, schedule = add_draft(store, store.active(), uuid4())
    assert result.state == "applied"
    campaign = Campaign.objects.get()
    owner = str(campaign.pk)
    sent = content(owner, kind="email", slot="initial", subject="Sent")
    spare = content(owner, kind="email", slot="initial", subject="Spare")
    added(store, campaign, sent, spare, schedule=schedule, sent=sent)
    return campaign, sent, spare


def saved(kind, slot):
    """The applied revisions of one slot: each ``subject`` and ``html``."""
    rows = SystemConfiguration.objects.get().active_configuration.content_versions
    return list(rows.filter(kind=kind, slot=slot).values("subject", "html"))


def test_the_editor_saves_a_page_and_an_email_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Inside the campaign wizard the content editor saves directly: a page's
    text, then one email revision's subject, each as the page saves it."""
    store = auth_service.store
    _, _, spare = emails(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)

    code, page, _ = run(
        "get", "content_edit", "kind=page", "slot=welcome", secret=secret
    )
    assert code == 0, page
    known = requests()
    saved_directly(run, secret, page, "content-form", "html=<p>Welcome in</p>")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    assert [row["html"] for row in saved("page", "welcome")] == ["<p>Welcome in</p>"]

    target = f"revision_id={spare['id']}"
    code, page, _ = run(
        "get", "content_revision", "kind=email", "slot=initial", target, secret=secret
    )
    assert code == 0, page
    assert form(page, "content-form")["fields"][0]["value"] == "Spare"
    known = requests()
    saved_directly(run, secret, page, "content-form", "subject=Spare, renamed")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    subjects = {row["subject"] for row in saved("email", "initial")}
    assert "Spare, renamed" in subjects and "Spare" not in subjects


def test_a_page_of_the_parishs_own_is_added_and_deleted_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Add a page's form, then the list's Rename and Delete, each by its review."""
    live(auth_service.store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)

    def change(route, name, *fields, by="page-order-review-apply", yes=False):
        """Post one form of a page, then its review's Apply."""
        code, page, _ = run("get", route, secret=secret)
        assert code == 0, page
        known = requests()
        review = reviewed(run, secret, page, name, *fields)
        apply(run, secret, review, by, *["--yes"] * yes)
        [request_id] = set(requests()) - set(known)
        applied(auth_service, request_id)

    change(
        "content_page_add",
        "own-page-add-form",
        "title=Our hall",
        "html=<p>Hi</p>",
        by="own-page-add-review-apply",
    )
    assert [row["html"] for row in saved("page", "own_1")] == ["<p>Hi</p>"]
    change("content_catalog", "own-page-rename-own_1", "title=Our new hall")
    change("content_catalog", "own-page-delete-own_1", yes=True)
    assert saved("page", "own_1") == []


def test_the_cannot_boxes_are_set_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """The page of "cannot attend Mass", then the box off, each by the tab's review."""
    emails(auth_service.store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)

    def change(*fields):
        """Post the tab's form, then its review's Apply; the stored boxes."""
        code, page, _ = run("get", "content_catalog", secret=secret)
        assert code == 0, page
        known = requests()
        review = reviewed(
            run, secret, page, "page-order-form", *fields, "--submit", "save=boxes"
        )
        apply(run, secret, review, "page-order-review-apply")
        [request_id] = set(requests()) - set(known)
        applied(auth_service, request_id)
        values = Campaign.objects.get().active_configuration.values
        return values.get("family_boxes")

    assert change("attend_page=census") == {"off": [], "attend_page": "census"}
    off = {"off": ["cannot_attend"], "attend_page": "census"}
    assert change("box=") == off
    assert change("box=cannot_attend") == {"off": [], "attend_page": "census"}


def test_a_live_campaigns_page_is_reviewed_and_applied_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Outside the wizard the editor's Save is its review, whose dialog's
    Apply records the change."""
    live(auth_service.store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run(
        "get", "content_edit", "kind=page", "slot=welcome", secret=secret
    )
    assert code == 0, page
    known = requests()
    review = reviewed(run, secret, page, "content-form", "html=<p>Welcome back</p>")
    assert requests() == known
    apply(run, secret, review, "content-review-apply")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    assert {row["html"] for row in saved("page", "welcome")} >= {"<p>Welcome back</p>"}


def test_unused_emails_are_deleted_and_history_read_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """Pages and emails' email table Delete is a destructive confirmation,
    refused without --yes; Content history lists the sent email's retained
    revision, whose sample is read through its link."""
    store = auth_service.store
    _, sent, spare = emails(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "content_catalog", "tab=emails", secret=secret)
    assert code == 0, page
    delete = form(page, "email-initial-actions")
    assert delete["confirm"] == "destructive"
    [choice] = delete["fields"]
    # Only the unused email may be deleted; the sent one is not offered.
    assert {item["value"] for item in choice["choices"]} == {spare["id"]}
    saved_page = run.save(page, "catalog")
    argv = ("post", "--from", saved_page, "--form", "email-initial-actions")
    known = requests()
    code, refused, _ = run(*argv, f"revision_id={spare['id']}", secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert requests() == known
    code, landed, _ = run(*argv, f"revision_id={spare['id']}", "--yes", secret=secret)
    assert code == 0, landed
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    assert {row["subject"] for row in saved("email", "initial")} == {"Sent"}

    code, history, _ = run("get", "content_history", secret=secret)
    assert code == 0, history
    # The sent email's revision, then the deleted one's under the removed (#4402).
    link, removed = (
        item for item in history["links"] if item["page"] == "content_history_revision"
    )
    assert link["args"]["revision_id"] == sent["id"]
    assert removed["args"]["revision_id"] == spare["id"]
    code, revision, _ = run(
        "get",
        "content_history_revision",
        f"revision_id={link['args']['revision_id']}",
        secret=secret,
    )
    assert code == 0, revision
    assert revision["page"]["name"] == "content_history_revision"


def test_the_no_reminders_workgroup_is_named_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """The WorkGroup page shows Family counts, so it is read and posted with
    ``--out``; its Save is its review, whose dialog's Apply records the
    change, which applies as the page's does."""
    store = auth_service.store
    emails(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = page_out(run, "get", "reminder_workgroup", secret=secret)
    assert code == 0, page
    known = requests()
    code, review, _ = page_out(
        run,
        "post",
        "--from",
        run.save(page, "workgroup"),
        "--form",
        "settings-form",
        "name=Staff",
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", review
    assert requests() == known
    assert form(review, "workgroup-review-apply")["hidden"]["preview"]
    code, landed, _ = page_out(
        run,
        "post",
        "--from",
        run.save(review, "review"),
        "--form",
        "workgroup-review-apply",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    campaign = Campaign.objects.get()
    assert campaign.active_configuration.values["reminder_workgroup"] == "Staff"


def test_a_campaign_image_is_removed_through_post(
    auth_service, google, media, monkeypatch, tmp_path
):
    """Campaign images' Remove this image is its review; the dialog's Apply
    records the removal, after which the slot shows no image."""
    store = auth_service.store
    row, path = artwork_draft(store)
    browser, _ = signed_in()
    page_apply(store, select(browser, auth_service, path, "banner", image(1625, 345)))
    assert "banner" in artwork(row)["images"]
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run("get", "artwork_settings", secret=secret)
    assert code == 0, page
    [remove] = [
        item
        for item in page["forms"]
        if (item.get("hidden") or {}).get("slot") == "banner"
        and item["target"]["page"] == "artwork_settings"
    ]
    known = requests()
    review = reviewed(run, secret, page, remove["id"], name="images")
    # A removal needs --yes: refused before anything is sent (#3762).
    assert form(review, "artwork-review-apply")["confirm"] == "destructive"
    argv = ("post", "--from", run.save(review, "review"))
    argv += ("--form", "artwork-review-apply")
    code, refused, _ = run(*argv, secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert requests() == known
    apply(run, secret, review, "artwork-review-apply", "--yes")
    [request_id] = set(requests()) - set(known)
    applied(auth_service, request_id)
    assert "banner" not in artwork(row).get("images", {})


def test_the_parishs_own_questions_are_set_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """One added in the spare row, then reworded with another choice, then deleted, each
    by the tab's review."""
    emails(auth_service.store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)

    def change(*fields):
        """Post the tab's form, then its review's Apply; the stored questions."""
        code, page, _ = run("get", "content_catalog", secret=secret)
        assert code == 0, page
        known = requests()
        submit = ("--submit", "save=questions")
        review = reviewed(run, secret, page, "page-order-form", *fields, *submit)
        apply(run, secret, review, "page-order-review-apply")
        [request_id] = set(requests()) - set(known)
        applied(auth_service, request_id)
        values = Campaign.objects.get().active_configuration.values
        return values["family_questions"]

    ways = ("q1-c1=By car", "q1-c2=On foot")
    value = change("q1-words=How do you come?", *ways, "q1-mandatory=on")
    [question] = value["questions"]
    assert question["kind"] == "choice" and question["mandatory"] is True
    assert [one["words"] for one in question["choices"]] == ["By car", "On foot"]
    value = change("q1-words=How?", "q1-c3=By bus", "q1-drop=1", "q1-mandatory=")
    [question] = value["questions"]
    assert question["words"] == "How?" and question["mandatory"] is False
    assert [one["id"] for one in question["choices"]] == [2, 3]
    assert change("question_drop=1") == {"last_id": 1, "questions": []}
