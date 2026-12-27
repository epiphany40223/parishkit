"""Financial share-option changes pass through the real installer and web grants."""

import json
import re
from html import unescape
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.share_forms import default_share_options
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole

from ..campaign_factory import campaign, financial
from ..test_share_forms import data_for
from .auth_builders import signed_in
from .campaign_builders import add_draft, change, command
from .task_logins import task_login
from .test_admin_navigation_postgresql import wizard_steps_only
from .test_campaign_views_postgresql import apply, fields, post, requested
from .test_parish_views_postgresql import token

pytestmark = pytest.mark.django_db(transaction=True)


def setup(store):
    """Use actual immutable applied configuration with saved financial options."""
    previous = default_share_options()
    result, _, _ = add_draft(
        store,
        store.active(),
        uuid4(),
        campaign(modules=["financial"], financial=financial(), share_options=previous),
    )
    assert result.state == "applied"
    row = Campaign.objects.get()
    return row, previous, "/admin/campaign/share-options/"


def test_share_option_apply_preserves_ids_and_produces_idempotent_receipt(
    auth_service, google
):
    """Changing one label and order never allocates a replacement campaign option."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    page = browser.get(path)
    assert page.status_code == 200
    # Inside the Campaign setup wizard the stepper is the one step indicator (#2976).
    assert wizard_steps_only(page)
    data = data_for(previous) | {
        "base_digest": store.active().digest,
        "options-0-label": "Updated option",
        "options-0-ORDER": "2",
        "options-1-ORDER": "1",
    }
    requests = ConfigurationChangeRequest.objects.count()
    preview = post(browser, path, data)
    # Review answers the review dialog's fragment, never a page (#750).
    assert b"data-review-answer" in preview.content
    assert b"data-review-preview" in preview.content
    assert b"settings-review" not in preview.content
    # A compact review (#1356): the relabel and the one option moved, one
    # line each, never both whole lists; the option shifted by the move has
    # no line, and nothing is recorded by the Review.
    text = preview.content.decode()
    lines = re.findall(r"<li>(.*?)</li>", text, flags=re.S)
    assert len(lines) == 2, lines
    assert lines[0].startswith('<span class="compact-review-field">Full label:</span>')
    assert lines[0].endswith(" Updated option")
    assert lines[1].startswith(
        '<span class="compact-review-field">Position of “Updated option”:</span> 1 '
    )
    assert lines[1].endswith(" 2")
    assert '<ul class="compact-review" id="share-review-summary">' in text
    assert "<ol>" not in text
    assert ConfigurationChangeRequest.objects.count() == requests
    proposal = token(preview)
    response = post(browser, path, {"action": "confirm", "preview": proposal})
    apply(store, response)
    # Apply answers with the change's status, which the dialog follows.
    status_url = reverse("admin:configuration_request", args=[requested(response)])
    assert response["Location"] == status_url
    status = browser.get(status_url).content
    assert b"Applied: your change is saved" in status
    assert f'<a href="{path}">Return to Share options</a>'.encode() in status
    row.refresh_from_db()
    options = row.active_configuration.values["share_options"]
    assert [item["id"] for item in options[:2]] == [
        previous[1]["id"],
        previous[0]["id"],
    ]
    assert options[1]["label"] == "Updated option"
    assert (
        post(browser, path, {"action": "confirm", "preview": proposal})["Location"]
        == response["Location"]
    )
    # Once the campaign goes live the page still opens, for its short labels
    # (#1569), so the status page keeps its link.
    command(row, uuid4(), Action.ACTIVATE)
    assert browser.get(path).status_code == 200
    status = browser.get(status_url).content
    assert f'<a href="{path}">Return to Share options</a>'.encode() in status


@pytest.mark.parametrize(
    "changes",
    [
        {"options-0-label": "{{ family_code }}"},
        {"options-0-id": str(uuid4())},
        {"options-INITIAL_FORMS": "0"},
        {"options-99-label": "Ignored?"},
        {"mode": "production"},
        {"options-0-label": ["First", "Second"]},
    ],
)
def test_share_editor_rejects_invalid_and_hidden_values(auth_service, google, changes):
    """The form parser and server-held ID inventory reject unoffered intent."""
    store = auth_service.store
    _, previous, path = setup(store)
    browser, _ = signed_in()
    before = ConfigurationChangeRequest.objects.count()
    response = post(
        browser,
        path,
        data_for(previous) | {"base_digest": store.active().digest} | changes,
    )
    assert response.status_code == 400
    assert ConfigurationChangeRequest.objects.count() == before


def test_the_table_lists_its_words_and_ignores_a_blank_new_row(auth_service, google):
    """#2995: the page shows what each word a label may hold stands for in
    this campaign, and one hidden blank row; a post with that row left blank,
    and no order number in it, saves the rest, and one filled in is added
    where its position says."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    text = browser.get(path).content.decode()
    parish = store.active().document()["sections"]["parish"][0]["values"]["name"]
    assert f"<dt>{{{{ parish_name }}}}</dt><dd>{parish}</dd>" in text
    # What Families will see fills the same words in (share-preview.html).
    words = json.loads(unescape(re.search(r'data-words="([^"]*)"', text)[1]))
    assert words["one"]["parish_name"] == words["many"]["parish_name"] == parish
    assert (words["one"]["pronoun"], words["many"]["pronoun"]) == ("I", "We")
    assert text.count("data-reorder-item") == len(previous) + 1
    assert text.count("data-share-new") == 1
    new = {"label": "", "short_label": "", "ORDER": ""}
    blank = data_for(previous, extra=new) | {
        "base_digest": store.active().digest,
        "options-0-label": "Changed",
    }
    review = post(browser, path, blank).content.decode()
    lines = re.findall(r"<li>(.*?)</li>", review, flags=re.S)
    assert len(lines) == 1 and "Changed" in lines[0]
    filled = blank | {
        f"options-{len(previous)}-label": "A gift card",
        f"options-{len(previous)}-ORDER": "1",
        "options-0-DELETE": "on",
    }
    proposal = token(post(browser, path, filled))
    apply(store, post(browser, path, {"action": "confirm", "preview": proposal}))
    row.refresh_from_db()
    saved = row.active_configuration.values["share_options"]
    assert [option["label"] for option in saved] == [
        "A gift card",
        *(option["label"] for option in previous[1:]),
    ]


def test_share_preview_and_direct_mutation_are_rejected_after_live_lock(
    auth_service, google
):
    """A valid signature is not authority to modify an activated campaign."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    data = data_for(previous) | {
        "base_digest": store.active().digest,
        "options-0-label": "Changed",
    }
    proposal = token(post(browser, path, data))
    command(row, uuid4(), Action.ACTIVATE)
    assert (
        post(browser, path, {"action": "confirm", "preview": proposal}).status_code
        == 409
    )
    assert post(browser, path, data).status_code == 409


def test_share_editor_supports_restricted_web_and_explicit_empty_options(
    auth_service, google
):
    """Web may enqueue deletions but cannot install the resulting YAML itself."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    data = data_for(previous) | {"base_digest": store.active().digest}
    data.update({f"options-{index}-DELETE": "on" for index in range(len(previous))})
    with task_login(ServiceRole.WEB):
        assert browser.get(path).status_code == 200
        proposal = token(post(browser, path, data))
        response = post(browser, path, {"action": "confirm", "preview": proposal})
    apply(store, response)
    row.refresh_from_db()
    assert row.active_configuration.values["share_options"] == []


def test_share_noop_stale_base_and_wrong_route_cannot_apply(auth_service, google):
    """The signed receipt is tied to this campaign's share editor, not any route."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    data = data_for(previous) | {"base_digest": store.active().digest}
    response = post(browser, path, data)
    # A plain refusal for the review dialog (#750); the page's change gate
    # keeps it out of reach, so only a request bypassing the script meets it.
    assert response.status_code == 400
    assert response.json()["refusal"]["message"] == "No share options have changed."
    stale = post(browser, path, data | {"base_digest": "a" * 64})
    assert stale.status_code == 409
    assert stale.json()["refusal"]["message"] == (
        "This page changed in another tab or session."
    )
    assert token(post(browser, path, data | {"options-0-label": "Changed"}))
    # The page takes no query, not even an old in-place status (no legacy
    # addresses).
    assert browser.get(path + "?extra=1").status_code == 400
    assert browser.get(f"{path}?request={uuid4()}").status_code == 400
    assert post(browser, path, fields(store, row)).status_code == 400


def test_census_only_has_no_share_controls(auth_service, google):
    """Hidden Financial controls cannot create a selection in a census-only draft."""
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    browser, _ = signed_in()
    assert browser.get("/admin/campaign/share-options/").status_code == 409


def test_a_refused_apply_is_a_plain_refusal(auth_service, google):
    """A confirmation refused because the settings changed elsewhere is a
    plain refusal, which the review dialog shows (#750); nothing is
    recorded, and the page the reader returns to is unchanged by it."""
    store = auth_service.store
    row, previous, path = setup(store)
    browser, _ = signed_in()
    data = data_for(previous) | {
        "base_digest": store.active().digest,
        "options-0-label": "Reviewed label",
    }
    proposal = token(post(browser, path, data))
    other = [dict(option) for option in previous]
    other[0]["label"] = "Changed elsewhere"
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(row.pk),
                "values": {"share_options": other},
            }
        ],
    )
    before = ConfigurationChangeRequest.objects.count()
    refused = post(browser, path, {"action": "confirm", "preview": proposal})
    assert refused.status_code == 409
    assert (
        "This page changed in another tab or session."
        in refused.json()["refusal"]["message"]
    )
    assert ConfigurationChangeRequest.objects.count() == before
