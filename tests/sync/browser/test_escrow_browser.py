"""The escrow notice in a browser: the in-place confirm, and its states
under axe.

#2213 slice 4; credentials spec "Master key"; Sync UI spec, "Sync's layer"
and "The in-place helper". Rules: UI-R-010 (in place), UI-R-011 (no layout
shift), UI-R-013 (unavailable with a reason), UI-R-004 (out of date),
UI-A-002 (axe).

The autouse test keyring holds one key with no recorded escrow, so every
signed-in page here shows the notice, as an install that finished setup
before this slice would.
"""

from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect

from parishkit.sync import secrets
from parishkit.sync.secrets import keyring

from .conftest import ENGINES, axe_violations, visit
from .test_axe import SCHEMES, WIDTHS, open_page

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.escrow_unconfirmed,
]

MARK = "document.querySelector('.page-header h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('.page-header h1').dataset.mark"
LABEL = "I saved this key in our password manager"
REASON = f"Tick “{LABEL}” to confirm."
# A time after the fixture key's, so an added key sorts newest.
LATER = datetime(2099, 1, 1, tzinfo=UTC)


def record(page, method, part):
    """Collect every ``method`` request whose address contains ``part``."""
    seen = []
    page.on(
        "request",
        lambda request: (
            seen.append(request)
            if request.method == method and part in request.url
            else None
        ),
    )
    return seen


def top_of(page, selector):
    """The top edge of ``selector``'s box, relative to the document."""
    return page.evaluate(
        "s => document.querySelector(s).getBoundingClientRect().top + scrollY",
        selector,
    )


def test_confirm_waits_for_the_tickbox(page, app):
    """UI-R-013: Confirm is unavailable, with the reason in words beside it,
    until the box is ticked; pressing it meanwhile sends nothing; unticking
    makes it unavailable again."""
    visit(page, app.url("/"))
    posts = record(page, "POST", "/escrow/confirm/")
    button = page.locator("#escrow-confirm")
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#escrow-status")).to_have_text(REASON)
    button.click(force=True)
    page.get_by_label(LABEL).check()
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#escrow-status")).to_have_text("")
    page.get_by_label(LABEL).uncheck()
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#escrow-status")).to_have_text(REASON)
    assert posts == []


def test_confirming_happens_in_place(page, app):
    """UI-R-010 and UI-R-011: one request, no navigation; the notice gives
    way to a success notice that takes focus; the region keeps its height,
    so the page heading below does not move; the next page has no notice
    and the key is recorded."""
    visit(page, app.url("/settings/parish/"))
    page.evaluate(MARK)
    posts = record(page, "POST", "/escrow/confirm/")
    heading = top_of(page, ".page-header h1")
    expect(page.locator(".escrow-notice")).to_be_visible()
    page.get_by_label(LABEL).check()
    page.locator("#escrow-confirm").click()
    done = page.locator(".escrow-done")
    expect(done).to_be_visible()
    expect(done).to_contain_text("Confirmed")
    expect(done).to_be_focused()
    expect(page.locator(".escrow-notice")).to_have_count(0)
    assert top_of(page, ".page-header h1") == heading
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url("/settings/parish/")
    assert len(posts) == 1
    assert posts[0].headers.get("x-parishkit-region") == "escrow-region"
    assert secrets.unescrowed() == []
    visit(page, app.url("/settings/parish/"))
    expect(page.locator("#escrow-region")).to_have_count(0)


def test_a_key_added_meanwhile_is_out_of_date(page, app, sync_keyring):
    """UI-R-004: a key added after the page loaded makes the confirmation
    out of date; nothing is recorded; the notice now lists both keys, with
    the out-of-date summary focused and the box to tick again."""
    visit(page, app.url("/"))
    page.get_by_label(LABEL).check()
    added = keyring.create(sync_keyring, LATER)
    page.locator("#escrow-confirm").click()
    summary = page.locator("#escrow-region .error-summary")
    expect(summary).to_contain_text("This page is out of date")
    expect(summary).to_be_focused()
    expect(page.locator("#escrow-region")).to_contain_text(added.id)
    expect(
        page.get_by_label("I saved these keys in our password manager")
    ).not_to_be_checked()
    expect(page.locator("#escrow-confirm")).to_have_attribute("aria-disabled", "true")
    assert len(secrets.unescrowed()) == 2


def test_confirm_is_locked_while_an_update_installs(page, app, settings, tmp_path):
    """The barrier refuses the confirmation (not an exempt change), so the
    notice stays and Confirm is unavailable with the barrier's reason."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/"))
    page.get_by_label(LABEL).check()
    button = page.locator("#escrow-confirm")
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#escrow-status")).to_contain_text("Changes are paused")
    assert len(secrets.unescrowed()) == 1


@pytest.mark.parametrize("state", ["notice", "out-of-date", "confirmed"])
@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_escrow_states_have_no_axe_violations(
    browser_engine, app, axe_source, sync_keyring, state, width, scheme
):
    """UI-A-002: the notice, its out-of-date refusal and the confirmed state,
    at each width, in each scheme."""
    context, page = open_page(
        browser_engine, app, "/", signed_in=True, width=width, scheme=scheme
    )
    try:
        if state != "notice":
            page.get_by_label(LABEL).check()
            if state == "out-of-date":
                keyring.create(sync_keyring, LATER)
            page.locator("#escrow-confirm").click()
            target = ".escrow-done" if state == "confirmed" else ".error-summary"
            expect(page.locator(f"#escrow-region {target}")).to_be_visible()
        else:
            expect(page.locator(".escrow-notice")).to_be_visible()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
