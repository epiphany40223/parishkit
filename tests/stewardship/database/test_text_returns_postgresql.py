"""A page switched off and on again keeps its saved text for Families (#4191).

Real Google sessions, Campaign settings' own Review and Apply, the wizard's direct
save, the installer and the Family form: the text is back with its page, a draft
from before this is mended by the next save, and Share options is not Completed once
Financial stewardship took the parish's options away.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import re
from html import unescape
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_views
from parishkit.stewardship.accounts.campaign_forms import (
    FINANCIAL_REQUIRED,
    initial_fields,
)
from parishkit.stewardship.accounts.campaign_setup_file import Sources, plan
from parishkit.stewardship.accounts.campaign_wizard import progress
from parishkit.stewardship.accounts.campaign_wizard_models import CampaignSetupReview
from parishkit.stewardship.accounts.content_forms import default_values
from parishkit.stewardship.accounts.go_live_configuration import (
    configuration_readiness,
)
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.responses.page_content import (
    family_page_slots,
    render_pages,
)

from ..content_factory import content
from ..test_share_forms import data_for
from .auth_builders import signed_in
from .campaign_builders import change
from .response_builders import load_form, response_service, revisit, start  # noqa: F401
from .role_grants import web_login
from .test_campaign_setup_review_postgresql import keep, web
from .test_campaign_stepper_postgresql import status_of, stepper
from .test_campaign_views_postgresql import apply, fields, post, url
from .test_parish_views_postgresql import token
from .test_schedule_views_postgresql import setup as draft_with_reminder
from .test_share_views_postgresql import setup as financial_draft

pytestmark = pytest.mark.django_db(transaction=True)

WORDS = "<p>Our own words.</p>"
LEFT_OUT = "without its saved text: "


def words(response):
    """A page's words, without its markup."""
    text = re.sub(r"<[^>]+>", " ", unescape(response.content.decode()))
    return " ".join(text.split())


def saved(store, browser, row, drop=(), **changes):
    """Review and apply one Campaign settings change; return the review's words."""
    row.refresh_from_db()
    data = fields(store, row, **changes)
    review = post(
        browser, url(row), {key: data[key] for key in data if key not in drop}
    )
    assert review.status_code == 200, words(review)[:1500]
    apply(
        store, post(browser, url(row), {"action": "confirm", "preview": token(review)})
    )
    row.refresh_from_db()
    return words(review)


def with_text(store, row, slot, *, default=False, named=True):
    """Save a text for ``slot``; not ``named`` is the draft that #4191 left behind."""
    text = content(str(row.pk), slot=slot, html=WORDS, text="Our own words.")
    if default:
        text["values"] = default_values("page", slot, campaign_id=str(row.pk))
    patch = [{"operation": "add", "section": "content", **text}]
    row.refresh_from_db()
    if named:
        versions = row.active_configuration.values["content_versions"]
        patch.append(
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(row.pk),
                "values": {"content_versions": versions | {slot: text["id"]}},
            }
        )
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    row.refresh_from_db()
    return text["id"]


def problems(store, row):
    """What blocks going live in the applied configuration."""
    return configuration_readiness(
        store.active().document(), row.pk, ministries={4, 9}, funds={1, 2}
    ).problems


def in_the_file(store, row, slot):
    """Whether next year's starting file has the page's text."""
    texts = plan(store.active().document(), row.pk, Sources()).content["texts"]
    [entry] = [one for one in texts if one["key"] == f"page.{slot}"]
    return not entry["removed"]


@pytest.mark.parametrize(
    ("slot", "setting", "name", "default"),
    [
        ("additional", "additional_information", "Additional information", False),
        ("additional", "additional_information", "Additional information", True),
        ("census", "census", "Census", False),
        ("ministry", "ministry", "Ministry stewardship", False),
    ],
)
def test_a_text_comes_back_with_its_page(
    response_service, google, slot, setting, name, default
):
    """Off, the form has neither page nor text, and nothing is wrong. On again, the
    review says that the text is shown, and the Family gets it as before."""
    harness = response_service
    store, row = harness.service.store, harness.campaign
    start(harness)
    text = with_text(store, row, slot, default=default)
    with web_login():
        before = revisit(harness)["content"][slot]
    assert before
    browser, _ = signed_in()

    drop = ("ministry_duids",) if slot == "ministry" else ()
    review = saved(store, browser, row, drop=drop, **{setting: False})
    assert "saved text again" not in review
    assert slot not in row.active_configuration.values["content_versions"]
    assert "page_text_left_out" not in problems(store, row)
    assert LEFT_OUT not in words(browser.get(url(row)))
    with web_login():
        assert slot not in revisit(harness)["content"]

    back = {"ministry_duids": ["4", "9"]} if slot == "ministry" else {}
    review = saved(store, browser, row, **{setting: True}, **back)
    assert f"Families see this page's saved text again: {name}." in review
    assert row.active_configuration.values["content_versions"][slot] == text
    with web_login():
        assert revisit(harness)["content"][slot] == before
    assert "page_text_left_out" not in problems(store, row)
    assert in_the_file(store, row, slot)


@pytest.mark.parametrize("direct", [False, True])
def test_a_draft_left_without_its_text_is_mended_by_a_save(
    response_service, google, direct
):
    """Check and Campaign settings say it, and a save that changes nothing else mends
    it, through the review or the wizard's direct save. After that such a save is
    refused again."""
    harness = response_service
    store, row = harness.service.store, harness.campaign
    text = with_text(store, row, "additional", named=False)
    with web_login():
        assert "additional" not in load_form(harness)["content"]
    assert "page_text_left_out" in problems(store, row)
    assert not in_the_file(store, row, "additional")
    browser, _ = signed_in()
    check = words(browser.get(reverse("admin:go_live")))
    assert f"{LEFT_OUT}Additional information. Save Campaign settings" in check
    # No test email counts, so the save ends none (#4198).
    assert "Then send a new test email." not in check
    page = browser.get(url(row))
    assert f"{LEFT_OUT}Additional information." in words(page)
    # The page script takes the version field for a change, so Save can be used.
    assert re.search(
        r'<input type="hidden" name="base_digest"[^>]*data-saved-value=""',
        page.content.decode(),
    )

    if direct:
        data = fields(store, row) | {"action": "save", "request_key": str(uuid4())}
        apply(store, post(browser, url(row), data))
        row.refresh_from_db()
    else:
        review = saved(store, browser, row)
        assert "saved text again: Additional information." in review
    assert row.active_configuration.values["content_versions"] == {"additional": text}
    with web_login():
        assert "Our own words." in revisit(harness)["content"]["additional"]
    assert "page_text_left_out" not in problems(store, row)
    page = browser.get(url(row))
    assert LEFT_OUT not in words(page) and b"data-saved-value" not in page.content
    same = post(browser, url(row), fields(store, row))
    assert same.status_code == 400 and "No settings have changed." in words(same)


def test_new_dates_still_go_to_the_schedules_page(auth_service, google):
    """A left out text is nothing that somebody changed, so it doesn't stop a draft's
    new dates. It waits for the next save."""
    store = auth_service.store
    row, schedules = draft_with_reminder(store)
    with_text(store, row, "additional", named=False)
    browser, _ = signed_in()
    answer = post(browser, url(row), fields(store, row, end_date="2054-11-15"))
    assert answer.status_code == 302 and answer["Location"].startswith(schedules)


def test_the_pledge_page_and_the_share_options(auth_service, google, monkeypatch):
    """Financial stewardship off and on again: the page's text is back, and the
    parish's options are not. The step says so, until somebody saves or keeps them."""
    store = auth_service.store
    row, options, path = financial_draft(store)
    # The site has no ParishSoft data here, which would name the funds.
    monkeypatch.setattr(
        campaign_views, "_catalog", lambda *_: ([], [("1", "One"), ("2", "Two")])
    )
    first = initial_fields(row.active_configuration.values, digest="a" * 64)
    text = with_text(store, row, "financial")
    browser, _ = signed_in()

    def options_saved(label):
        """Save the first option with this label on Share options."""
        row.refresh_from_db()
        now = row.active_configuration.values["share_options"]
        data = data_for(now) | {
            "base_digest": store.active().digest,
            "options-0-label": label,
        }
        proposal = token(post(browser, path, data))
        apply(store, post(browser, path, {"action": "confirm", "preview": proposal}))
        row.refresh_from_db()

    def switched(on):
        """Switch Financial stewardship in Campaign settings."""
        given = {name: first[name] for name in FINANCIAL_REQUIRED} if on else {}
        drop = () if on else FINANCIAL_REQUIRED
        # A campaign asks for something.
        return saved(
            store, browser, row, drop, census=True, financial_enabled=on, **given
        )

    def shares_done():
        """Whether the wizard counts Share options as done, by a change or at all."""
        version = SystemConfiguration.objects.get().active_configuration
        found = progress(row, version)
        return "share_options" in found.saved, "share_options" in found.done

    def pledge_text():
        """The pledge page's text as the Family form draws it."""
        version = SystemConfiguration.objects.get().active_configuration
        applied = row.active_configuration
        pages = render_pages(version.pk, applied, family_page_slots(applied.values), {})
        return pages.get("financial")

    options_saved("Our own way to give")
    assert shares_done() == (True, True) and "Our own words." in pledge_text()
    switched(False)
    assert shares_done() == (False, False) and pledge_text() is None
    review = switched(True)
    assert "saved text again: Financial stewardship." in review
    assert row.active_configuration.values["content_versions"] == {"financial": text}
    assert "Our own words." in pledge_text()
    labels = [one["label"] for one in row.active_configuration.values["share_options"]]
    assert labels == [one["label"] for one in options]
    assert shares_done() == (False, False)
    region = stepper(browser.get(path).content)
    assert status_of(region, "Share options") == "Current step. Not done yet"

    # Another change of the settings takes no options, so it ends nothing. Nor
    # does a Continue on the parish's own options stand for them once they are gone.
    options_saved("Our own way again")
    assert keep(browser, "share_options").status_code == 303
    assert not CampaignSetupReview.objects.exists()
    saved(store, browser, row, name="Renamed campaign")
    assert shares_done() == (True, True)
    switched(False)
    switched(True)
    assert shares_done() == (False, False)
    assert keep(browser, "share_options").status_code == 303
    assert shares_done() == (False, True)
    with web():
        region = stepper(browser.get(path).content)
    assert status_of(region, "Share options") == "Current step. Completed"
