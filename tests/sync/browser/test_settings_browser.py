"""The Settings pages in a browser, and their states under axe.

Core spec "Settings"; Sync UI spec, "Settings", "The in-place helper", "Configuration
form", "Collection table" and "Common states"; UI-R-004, UI-R-010,
UI-R-013, UI-R-014, UI-R-015, UI-R-032, UI-A-002.
"""

import json
import re

import pytest
from playwright.sync_api import expect

from parishkit.sync import mail
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.providers import GOOGLE
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import limits
from parishkit.sync.secrets import credentials, slots

from .conftest import (
    ENGINES,
    LOST,
    PAGESHOW,
    axe_violations,
    back_from_cache,
    refill,
    visit,
    where,
)

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

# Each section's page (#2517).
ADMINS = "/settings/administrators/"
SIGN_IN = "/settings/sign-in/"
PARISH = "/settings/parish/"
PARISHSOFT = "/settings/parishsoft/"
EMAIL = "/settings/email/"
JOBS = "/settings/jobs/"
LOGS = "/settings/logs/"
LATER = "/settings/later/"
URLS = [ADMINS, SIGN_IN, PARISH, PARISHSOFT, EMAIL, JOBS, LOGS, LATER]
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
OTHER = "other@example.org"
MAINTENANCE = (
    "Changes are paused while Sync is being updated or repaired (Updating to 1.4.0)."
)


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


def other(bound=False):
    """A second administrator, linked to an account when ``bound``."""
    extra = {"issuer": "https://accounts.google.com", "subject": "s2"} if bound else {}
    return AllowlistEntry.objects.create(address=OTHER, **extra)


def flag(settings, tmp_path):
    """Raise the maintenance barrier with a reason."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")


def barrier_shown(page):
    """Wait until the page has read the barrier a refusal told it of.

    A 503 refusal shows its words at once, then sync.js reads the state
    and draws the barrier (banner, locks, the lines' reasons) in one go.
    A click that straddles that drawing can miss in WebKit: it hit-tests
    the release against the layout the drawing just invalidated, so the
    press is on Cancel, the release on its row, and the click goes to the
    form they share (seen in CI, review r14). A test clicks only once the
    page is still.
    """
    expect(page.locator(".maintenance-notice")).to_be_visible()


def hold_posts(page, part):
    """Hold every POST whose address contains ``part`` until the test
    continues it; other requests go through. Returns the held routes.

    The helper sends with fetch, so a held request leaves the page
    responsive (only a held native submission would hang evaluations).
    """
    held = []

    def handler(route):
        """Keep a POST; let anything else through."""
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    page.route(f"**{part}**", handler)
    return held


@pytest.fixture
def settings_page(page, app):
    """A signed-in page, with a Google sign-in app configured."""
    app.configure_provider()
    return page


# ---- The section links (#2517) ----------------------------------------------

NAV = "nav[aria-label='Settings sections']"
# The links' row: where its box and current link are, whether it is on one
# line, and the room its end fade may cover.
ROW = """(row) => {
  const box = (node) => {
    const {left, right, top} = node.getBoundingClientRect();
    return {left, right, top};
  };
  const links = [...row.querySelectorAll("a")];
  return {row: box(row), current: box(row.querySelector("[aria-current=page]")),
    tops: [...new Set(links.map((link) => Math.round(box(link).top)))],
    fade: parseFloat(getComputedStyle(row).scrollPaddingInlineEnd),
    left: row.scrollLeft, more: row.hasAttribute("data-more"),
    scrolls: row.scrollWidth > row.clientWidth, page: window.scrollY};
}"""
# Resolves after tabs.js has read a row whose size just changed: its size
# observer runs in a frame, and reads the row in the next one.
AFTER_A_FRAME = """() => new Promise((done) => requestAnimationFrame(() =>
  requestAnimationFrame(() => requestAnimationFrame(() => done()))))"""


# Text at 200% (set by script: the page's policy allows no inline style).
LARGE_TEXT = "document.documentElement.style.fontSize = '200%'"


@pytest.mark.parametrize("url", URLS)
def test_the_current_section_link_is_in_view_on_a_phone(settings_page, app, url):
    """UI conventions, "Section navigation": at 320 px the links stay on
    one line that scrolls sideways inside itself, the current link shows
    whole (clear of the end's fade), and the page neither scrolls sideways
    nor moves down."""
    page = settings_page
    page.set_viewport_size({"width": 320, "height": 700})
    visit(page, app.url(url))
    nav = page.locator(NAV)
    if url != LATER:
        expect(nav).to_have_attribute("data-more", "")
    page.evaluate(AFTER_A_FRAME)
    seen = nav.evaluate(ROW)
    assert seen["scrolls"] and len(seen["tops"]) == 1, seen
    assert seen["more"] == (url != LATER), seen
    room = seen["fade"] if seen["more"] else 0
    # WebKit scrolls by whole pixels, so the link can stop up to one short.
    assert seen["current"]["left"] >= seen["row"]["left"] - 1, seen
    assert seen["current"]["right"] <= seen["row"]["right"] - room + 1, seen
    assert seen["page"] == 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_links_row_scrolled_by_hand_stays(settings_page, app):
    """The row moves only as the page opens or its width changes: scrolled
    back to its start on the last section it stays there, also when only
    the window's height changes."""
    page = settings_page
    page.set_viewport_size({"width": 320, "height": 700})
    visit(page, app.url(LATER))
    nav = page.locator(NAV)
    page.evaluate(AFTER_A_FRAME)
    assert nav.evaluate(ROW)["left"] > 0
    nav.evaluate("(row) => { row.scrollLeft = 0; }")
    expect(nav).to_have_attribute("data-more", "")
    page.set_viewport_size({"width": 320, "height": 600})
    page.evaluate(AFTER_A_FRAME)
    assert nav.evaluate(ROW)["left"] == 0
    page.set_viewport_size({"width": 330, "height": 600})
    expect(nav).not_to_have_attribute("data-more", "")
    seen = nav.evaluate(ROW)
    assert seen["current"]["right"] <= seen["row"]["right"] + 1, seen


def test_a_link_too_wide_for_the_row_keeps_its_start_in_view(settings_page, app):
    """At 320 px and 200% text a long section name ("Mail and
    notifications") cannot clear the fade at both ends: its start shows,
    and stays there however often the row's size changes."""
    page = settings_page
    page.set_viewport_size({"width": 320, "height": 700})
    visit(page, app.url(LATER))
    page.evaluate(LARGE_TEXT)
    nav = page.locator(NAV)
    nav.evaluate("""(row) => {
      const link = row.querySelector("[aria-current=page]");
      link.textContent = "Mail and notifications";
      // Not the last one, or the row's own end would hold it in place.
      row.append(row.firstElementChild);
    }""")
    for width in (321, 322, 323, 324):
        page.set_viewport_size({"width": width, "height": 700})
        page.evaluate(AFTER_A_FRAME)
        seen = nav.evaluate(ROW)
        row, link = seen["row"], seen["current"]
        room = row["right"] - row["left"] - 2 * seen["fade"]
        assert link["right"] - link["left"] > room, seen
        assert link["left"] == pytest.approx(row["left"], abs=1), seen


@pytest.mark.parametrize("url", URLS)
def test_large_text_on_a_phone_scrolls_no_page_sideways(settings_page, app, url):
    """UI-A-001 (WCAG's Resize Text): at 320 px and 200% text each section
    still fits; what is wider than the screen is named in the failure."""
    page = settings_page
    other(bound=True)
    page.set_viewport_size({"width": 320, "height": 900})
    visit(page, app.url(url))
    page.evaluate(LARGE_TEXT)
    page.evaluate(AFTER_A_FRAME)
    wide = page.evaluate("""() => {
      if (document.documentElement.scrollWidth <= window.innerWidth) return [];
      return [document.documentElement.scrollWidth,
        ...[...document.querySelectorAll("body *")]
          .filter((el) => el.getBoundingClientRect().right > window.innerWidth)
          .map((el) => `${el.tagName}#${el.id}.${el.getAttribute("class")} ` +
            el.getBoundingClientRect().right)];
    }""")
    assert not wide, "\n".join(map(str, wide))


def test_the_section_links_fit_a_laptop_and_open_each_page(settings_page, app):
    """Each link opens its section's page, with its own heading and the
    sidebar's Settings entry still marked; the row fits, with no fade."""
    page = settings_page
    page.set_viewport_size({"width": 1280, "height": 800})
    visit(page, app.url("/settings/"))
    assert page.url == app.url(ADMINS)
    nav = page.locator(NAV)
    entry = page.locator("#sidebar a", has_text="Settings")
    for name, url, heading in (
        ("Sign-in", SIGN_IN, "Sign-in provider"),
        ("Parish", PARISH, "Time zone"),
        ("ParishSoft", PARISHSOFT, "ParishSoft connection"),
        ("Email", EMAIL, "Email"),
        ("Logs", LOGS, "Log limits"),
        ("Coming later", LATER, "Coming later"),
        ("Administrators", ADMINS, "Administrators"),
    ):
        nav.get_by_role("link", name=name, exact=True).click()
        expect(page).to_have_url(app.url(url))
        expect(page.locator(".settings h2").first).to_have_text(heading)
        expect(nav.locator("[aria-current=page]")).to_have_text(name)
        kind = "page" if url == ADMINS else "true"
        expect(entry).to_have_attribute("aria-current", kind)
        page.evaluate(AFTER_A_FRAME)
        seen = nav.evaluate(ROW)
        assert not seen["scrolls"] and not seen["more"], seen


def test_moving_to_another_section_with_changes_asks_first(settings_page, app):
    """Sync UI spec "Settings": a section link leaves the page, so unsaved
    changes ask first, and staying keeps them."""
    page = settings_page
    visit(page, app.url(PARISH))
    page.locator("#s-tz").select_option("America/Denver")
    with page.expect_event("dialog") as asked:
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator(NAV).get_by_role("link", name="Logs").click(no_wait_after=True)
    assert asked.value.type == "beforeunload"
    expect(page.locator("#s-tz")).to_have_value("America/Denver")
    assert page.url == app.url(PARISH)


# ---- Saving in place --------------------------------------------------------


def test_save_is_unavailable_until_something_changes(settings_page, app):
    """Sync UI spec "Configuration form": Save says "No changes to save"
    until the section changes, and again once it is changed back."""
    page = settings_page
    visit(page, app.url(PARISH))
    save = page.locator("#timezone-save")
    expect(save).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#timezone-status")).to_have_text("No changes to save.")
    page.locator("#s-tz").select_option("America/Denver")
    expect(save).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#timezone-status")).to_have_text("")
    page.locator("#s-tz").select_option("UTC")
    expect(save).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#timezone-status")).to_have_text("No changes to save.")


def test_a_clicked_save_refused_keeps_the_changes_and_says_so_once(settings_page, app):
    """A Save clicked with the mouse and refused: focus comes back to Save
    (UI-R-010) by really moving there (sync.js ``refocus``: WebKit kept
    Shift+Tab stuck otherwise), and that has no side effects. The change
    is still unsaved (Save available, leaving asks first), no field shows
    an error, and the outcome is on the status line once."""
    page = settings_page
    visit(page, app.url(PARISH))
    page.locator("#s-tz").select_option("America/Denver")
    page.route(
        "**/settings/**",
        lambda route: (
            route.fulfill(status=500, body="Server Error")
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    save = page.locator("#timezone-save")
    save.click()
    status = page.locator("#timezone-status")
    expect(status).to_have_text(
        "Sync couldn't finish this. Reload the page, then try again."
    )
    expect(save).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(save).not_to_be_focused()
    expect(save).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#s-tz")).to_have_value("America/Denver")
    expect(page.locator(".field-error:not(:empty)")).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="couldn't finish")).to_have_count(
        1
    )
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.dismiss()))
    page.close(run_before_unload=True)
    page.wait_for_timeout(300)
    assert asked == ["beforeunload"]


def test_a_section_saves_in_place(settings_page, app):
    """UI-R-010: one request, the section swapped, the outcome on its line,
    focus back on Save, no reload."""
    page = settings_page
    visit(page, app.url(PARISH))
    page.evaluate(MARK)
    posts = record(page, "POST", PARISH)
    page.locator("#s-tz").select_option("America/Denver")
    page.locator("#timezone-save").click()
    expect(page.locator("#timezone-status")).to_contain_text(
        "Saved. Schedules run in Mountain (Denver) time."
    )
    expect(page.locator("#timezone-save")).to_be_focused()
    expect(page.locator("#timezone-save")).to_have_attribute("aria-disabled", "true")
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url(PARISH)
    assert len(posts) == 1
    assert posts[0].headers.get("x-parishkit-region") == "timezone-region"
    assert CoreSettings.load().timezone == "America/Denver"


@pytest.mark.parametrize("megabytes", [961, 458])
def test_how_many_jobs_run_at_once(
    settings_page, app, tmp_path, monkeypatch, megabytes
):
    """Chosen and saved in place; on a small server more than one can't be
    chosen, and the page says why."""
    monkeypatch.setattr(limits, "MEMINFO", tmp_path / "meminfo")
    limits.MEMINFO.write_text(f"MemTotal:  {megabytes * 1024} kB\n")
    page = settings_page
    visit(page, app.url(JOBS))
    two = page.get_by_role("radio", name="Up to two")
    save = page.locator("#jobs-save")
    expect(save).to_have_attribute("aria-disabled", "true")
    if megabytes < 900:
        one = page.get_by_role("radio", name="One at a time")
        expect(two).to_have_attribute("aria-disabled", "true")
        expect(two).to_have_accessible_description(re.compile("sold with 1 GB"))
        # By the keyboard it can be reached, to hear why, and not chosen.
        one.focus()
        page.keyboard.press("ArrowDown")
        expect(two).to_be_focused()
        expect(one).to_be_checked()
        two.click(force=True)
        expect(one).to_be_checked()
        expect(save).to_have_attribute("aria-disabled", "true")
        return
    two.check()
    expect(save).not_to_have_attribute("aria-disabled", "true")
    save.click()
    expect(page.locator("#jobs-status-outcome")).to_contain_text("This counts at once.")
    expect(page.get_by_role("radio", name="Up to two")).to_be_checked()
    assert limits.in_force() == 2


def send_from(monkeypatch, answer="sent"):
    """Choose a made-up account for Sync's email. Its tests are answered with
    ``answer`` and sent nowhere. Returns whom each went to."""
    key = {
        "type": "service_account",
        "client_email": "mail@example-project.iam.gserviceaccount.com",
        "private_key_id": "made-up",
        "private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n",
    }
    fields = {"key_json": json.dumps(key), "subject": "no-reply@example.org"}
    name, _ = credentials.save(
        "google_service_account", fields, label="Parish mail", actor=OTHER
    )
    slots.bind("core", mail.SLOT, name, actor=OTHER)
    asked = []

    def send_test(who, to, link):
        """In the place of the real one."""
        asked.append(to)
        return answer

    monkeypatch.setattr(mail, "sender", lambda: None)
    monkeypatch.setattr(mail, "send_test", send_test)
    return asked


def test_a_test_message_waits_for_the_save(settings_page, app, monkeypatch):
    """It uses what is saved (UI-R-013), and its answer stands on its own
    line. Nothing is swapped, so focus and what is typed stay."""
    asked = send_from(monkeypatch)
    page = settings_page
    visit(page, app.url(EMAIL))
    name, test = page.get_by_label("Sender's name"), page.locator("#mail-test")
    name.fill("St. Example Parish")
    expect(test).to_have_attribute("aria-disabled", "true")
    expect(test).to_have_accessible_description("Save your changes first.")
    test.click(force=True)
    name.fill("ParishKit Sync")
    expect(test).not_to_have_attribute("aria-disabled", "true")
    name.fill("St. Example Parish")
    page.locator("#email-save").click()
    expect(page.locator("#email-status-outcome")).to_have_text(
        "Saved. The next email uses this name."
    )
    assert asked == []
    page.evaluate(MARK)
    test.click()
    line = page.locator("#mail-test-status-outcome")
    expect(line).to_have_text("Sent. It should arrive within a minute.")
    expect(test).to_be_focused()
    expect(name).to_have_value("St. Example Parish")
    assert page.evaluate(MARKED) == "kept" and len(asked) == 1


def test_a_test_message_that_fails_says_why(settings_page, app, monkeypatch):
    """While it is out the name can still be changed, and stays."""
    send_from(monkeypatch, "not_allowed")
    page = settings_page
    held = hold_posts(page, "/settings/email/test/")
    visit(page, app.url(EMAIL))
    test = page.locator("#mail-test")
    test.click()
    expect(page.locator("#mail-test-status")).to_contain_text("Sending…")
    expect(test).to_have_attribute("aria-busy", "true")
    page.get_by_label("Sender's name").fill("St. Example Parish")
    held[0].continue_()
    line = page.locator("#mail-test-status-outcome")
    expect(line).to_contain_text("this key may not send email yet")
    expect(page.get_by_label("Sender's name")).to_have_value("St. Example Parish")
    expect(page.locator("#email-save")).not_to_have_attribute("aria-disabled", "true")
    expect(test).to_have_attribute("aria-disabled", "true")


def test_the_steps_stay_within_reach(settings_page, app, monkeypatch):
    """Folded once an account is chosen, and a Save leaves them as they are."""
    send_from(monkeypatch)
    page = settings_page
    visit(page, app.url(EMAIL))
    steps = page.locator("#mail-steps ol")
    expect(steps).to_be_hidden()
    page.get_by_text("What Google needs").click()
    expect(steps).to_contain_text("client_id")
    page.get_by_label("Sender's name").fill("St. Example Parish")
    page.locator("#email-save").click()
    expect(page.locator("#email-status-outcome")).to_contain_text("Saved.")
    expect(steps).to_be_visible()


def test_a_stale_save_is_refused_out_of_date(settings_page, app):
    """UI-R-004: someone else saved first; nothing is saved, the summary
    takes focus, the edit stays and Save waits for a reload."""
    page = settings_page
    visit(page, app.url(PARISH))
    settings = CoreSettings.load()
    settings.timezone = "America/Chicago"
    settings.save()
    page.locator("#s-tz").select_option("America/Denver")
    page.locator("#timezone-save").click()
    summary = page.locator("#timezone-region .error-summary")
    expect(summary).to_contain_text("This page is out of date")
    expect(summary).to_be_focused()
    expect(page.locator("#s-tz")).to_have_value("America/Denver")
    expect(page.locator("#timezone-save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#timezone-status")).to_contain_text(
        "Reload the page to save again."
    )
    assert CoreSettings.load().timezone == "America/Chicago"


def test_a_refused_save_focuses_the_summary_and_marks_the_field(settings_page, app):
    """UI-R-015: the summary takes focus and links to the field; editing
    the field clears its mark."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    page.locator("#s-client-id").fill("")
    page.locator("#provider-save").click()
    summary = page.locator("#provider-region .error-summary")
    expect(summary).to_be_focused()
    expect(summary).to_contain_text("Enter the client ID")
    field = page.locator("#s-client-id")
    expect(field).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#s-client-id-error")).to_contain_text("Enter the client ID")
    # A refused form shows what was sent, so Save stays available.
    expect(page.locator("#provider-save")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    field.fill("client-id")
    expect(field).not_to_have_attribute("aria-invalid", "true")
    expect(page.locator("#s-client-id-error")).to_have_text("")


# A field's computed look: what marks it refused, and its size.
FIELD_LOOK = """(node) => {
  const style = getComputedStyle(node);
  const box = node.getBoundingClientRect();
  return {border: style.borderTopColor, shadow: style.boxShadow,
    outline: [style.outlineStyle, style.outlineWidth, style.outlineOffset],
    focused: node.matches(":focus-visible"),
    size: [box.width, box.height]};
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_field_is_marked_without_colour_alone(settings_page, app, scheme):
    """UI-A-006, UI-R-022: a refused field is marked by more than its
    colour. A doubled edge (an inset shadow in the error colour) marks it;
    in forced colours, which drop shadows and repaint borders, an outline
    inside its border does, and keyboard focus shows the focus ring instead,
    outside the edge. UI-R-011: the refusal changes no field's size
    (#2944). Chromium must emulate forced colours; another engine is checked
    there too when it does."""
    page = settings_page
    page.emulate_media(color_scheme=scheme)
    visit(page, app.url(SIGN_IN))
    field = page.locator("#s-client-id")
    before = field.evaluate(FIELD_LOOK)
    assert before["shadow"] == "none"
    field.fill("")
    page.locator("#provider-save").click()
    expect(page.locator("#provider-region .error-summary")).to_be_focused()
    expect(field).to_have_attribute("aria-invalid", "true")
    refused = field.evaluate(FIELD_LOOK)
    assert refused["size"] == before["size"]
    assert refused["border"] != before["border"]
    assert refused["shadow"] == f"{refused['border']} 0px 0px 0px 1px inset"

    page.emulate_media(color_scheme=scheme, forced_colors="active")
    forced = page.evaluate("matchMedia('(forced-colors: active)').matches")
    assert forced or page.context.browser.browser_type.name != "chromium"
    if forced:
        look = field.evaluate(FIELD_LOOK)
        assert look["outline"] == ["solid", "1px", "-2px"]
        assert look["size"] == before["size"]
        field.focus()
        look = field.evaluate(FIELD_LOOK)
        assert look["focused"]
        assert look["outline"] == ["solid", "2px", "2px"]
        page.locator("#provider-region .error-summary").focus()

    # Outside forced colours no outline marks it; focused, the edge stays
    # and the ring stands outside it.
    page.emulate_media(color_scheme=scheme, forced_colors="none")
    assert field.evaluate(FIELD_LOOK)["outline"][0] == "none"
    field.focus()
    look = field.evaluate(FIELD_LOOK)
    assert look["focused"]
    assert look["outline"] == ["solid", "2px", "2px"]
    assert look["shadow"] == refused["shadow"]
    assert look["border"] == refused["border"]
    assert look["size"] == before["size"]


def test_the_provider_says_before_saving_who_is_signed_out(settings_page, app):
    """A new client ID warns that everyone is signed out; a new secret alone
    does not. Microsoft's tenant field shows only for Microsoft (UI-R-014)."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    status = page.locator("#provider-status")
    page.locator("#s-secret").fill("new-secret")
    expect(status).to_have_text("Saving keeps everyone signed in.")
    page.locator("#s-client-id").fill("another-client")
    expect(status).to_have_text("Saving signs every administrator out, you included.")
    tenant = page.locator("#s-tenant")
    expect(tenant).to_be_hidden()
    expect(tenant).to_be_disabled()
    page.locator("label").filter(has_text="Microsoft Entra").click()
    expect(tenant).to_be_visible()
    expect(tenant).to_be_enabled()
    expect(page.locator("#s-redirect")).to_have_value(
        app.url("/sign-in/entra/callback/")
    )


@pytest.mark.parametrize("width", [1280, 320])
def test_the_secrets_help_follows_the_app_and_moves_nothing(settings_page, app, width):
    """Core spec "Settings": a saved secret belongs to one app, so once the
    client ID or provider differs the secret's help asks for the new app's,
    and goes back with the edit. UI-R-011: a new client ID moves no field.
    The wording hidden is not part of the field's description."""
    page = settings_page
    page.set_viewport_size({"width": width, "height": 900})
    visit(page, app.url(SIGN_IN))
    secret = page.locator("#s-secret")
    client = page.locator("#s-client-id")
    saved = (
        "A client secret is saved; it is never shown. Enter a new one only to "
        "replace it."
    )
    new = "Paste the new app's client secret. It is never shown once saved."
    expect(secret).to_have_accessible_description(saved)
    expect(secret).to_have_attribute("placeholder", "Saved")
    tops = """() => ["s-secret", "provider-save"].map((id) =>
      document.getElementById(id).getBoundingClientRect().top + window.scrollY)"""
    before = page.evaluate(tops)
    client.fill("another-client")
    expect(secret).to_have_accessible_description(new)
    expect(secret).to_have_attribute("placeholder", "")
    assert page.evaluate(tops) == pytest.approx(before, abs=0.5)
    client.fill("client-id")
    expect(secret).to_have_accessible_description(saved)
    page.locator("label").filter(has_text="Microsoft Entra").click()
    expect(secret).to_have_accessible_description(
        "Paste the new app's secret: its Value, not its Secret ID. It is never "
        "shown once saved."
    )


def test_the_provider_hint_goes_with_nothing_to_save(settings_page, app):
    """An edit undone leaves nothing to save: Save says why, and the hint
    about saving goes too, so it never comes back with nothing to save
    (review r8, settings LOW)."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    status = page.locator("#provider-status")
    client = page.locator("#s-client-id")
    saved = client.input_value()
    client.fill("another-client")
    expect(status).to_have_text("Saving signs every administrator out, you included.")
    client.fill(saved)
    expect(page.locator("#provider-save")).to_have_attribute("aria-disabled", "true")
    expect(status).to_have_attribute("data-hint", "")
    expect(status).not_to_contain_text("Saving signs")


# ---- Administrators ---------------------------------------------------------


def test_remove_asks_first_and_cancel_returns_to_the_row(settings_page, app):
    """UI-R-032: Remove opens its dialog; Cancel closes it with nothing
    sent and focus back on the row's button."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    posts = record(page, "POST", "/settings/administrators/")
    page.locator(f"#remove-{entry.pk}").click()
    dialog = page.locator(f"#remove-dialog-{entry.pk}")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text(f"Remove {OTHER}?")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(f"#remove-{entry.pk}")).to_be_focused()
    page.wait_for_timeout(300)
    assert posts == []
    assert AllowlistEntry.objects.filter(address=OTHER).exists()


# Resolves after the tasks already queued (a dialog's close event) ran.
AFTER_A_TASK = "() => new Promise((done) => setTimeout(() => setTimeout(done)))"
ACTIVE = "document.activeElement === document.body ? 'body' : document.activeElement.id"


@pytest.mark.parametrize("redrawn", [False, True], ids=["kept", "redrawn"])
@pytest.mark.parametrize("how", ["cancel", "escape"])
def test_cancel_and_escape_put_focus_on_the_rows_button(
    settings_page, app, how, redrawn
):
    """Cancel or Escape closes Remove's dialog with focus ON the row's
    button, in every engine, whether or not the browser put it back
    there itself (sync.js's focus rule; review r8), also when the button
    was drawn again while the dialog was open (the browser's own return
    then has nowhere to go: the rule finds the new one by its key)."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator(f"#remove-{entry.pk}").focus()
    page.keyboard.press("Enter")
    dialog = page.locator(f"#remove-dialog-{entry.pk}")
    expect(dialog).to_be_visible()
    if redrawn:
        page.locator(f"#remove-{entry.pk}").evaluate(
            "el => el.replaceWith(el.cloneNode(true))"
        )
    if how == "cancel":
        dialog.get_by_role("button", name="Cancel").click()
    else:
        page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.evaluate(AFTER_A_TASK)
    assert page.evaluate(ACTIVE) == f"remove-{entry.pk}"


@pytest.mark.parametrize("when", ["open", "answered"])
def test_focus_a_script_puts_elsewhere_survives_the_close(settings_page, app, when):
    """A script that closes a dialog still on the page and puts focus on
    another live element itself (as settings.js's follow() does after an
    answer; here the Add field, which had no part in opening it) keeps it
    there: the close event, a task later, reaches sync.js's close handler,
    which gives focus back only while it is still adrift (its focus rule;
    review r8, worker 1). "answered": Remove's request got its answer
    first, one that swaps nothing (the server failed: said on the
    dialog's line), so the dialog is still open and on the page when it
    closes; the old close handler, which focused the row's button on
    every close, fails it (review r9 L1)."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator(f"#remove-{entry.pk}").click()
    expect(page.locator(f"#remove-dialog-{entry.pk}")).to_be_visible()
    if when == "answered":
        held = hold_posts(page, "/settings/")
        page.locator(f"#remove-confirm-{entry.pk}").click()
        assert len(held) == 1
        held[0].fulfill(status=500, content_type="text/html", body="")
        expect(page.locator(f"#remove-status-{entry.pk}")).to_contain_text(
            "Sync couldn't finish this."
        )
        expect(page.locator(f"#remove-dialog-{entry.pk}")).to_be_visible()
    page.evaluate(
        f"""() => {{ document.getElementById("remove-dialog-{entry.pk}").close();
        document.getElementById("s-admin-address").focus(); }}"""
    )
    page.evaluate(AFTER_A_TASK)
    assert page.evaluate(ACTIVE) == "s-admin-address"


def test_a_refused_row_action_keeps_focus_on_its_summary(settings_page, app):
    """Remove refused as out of date answers with the section redrawn and
    its error summary focused (settings.js's follow()). The dialog sits
    in the section the answer replaces, so it goes with it and sync.js's
    close handler never sees a close: this covers only that focus stays
    on the summary, also a task later, never the row's button (review
    r8, worker 1; review r9 L1)."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator(f"#remove-{entry.pk}").click()
    AllowlistEntry.objects.create(address="third@example.org")  # out of date
    page.locator(f"#remove-confirm-{entry.pk}").click()
    summary = page.locator("#admins-region .error-summary")
    expect(summary).to_be_focused()
    page.evaluate(AFTER_A_TASK)
    assert page.evaluate("document.activeElement.classList.contains('error-summary')")
    page.wait_for_timeout(100)
    expect(summary).to_be_focused()


def test_remove_confirmed_saves_in_place(settings_page, app):
    """The confirmed Remove saves in place: the dialog closes, the row goes,
    the outcome shows under the list and focus lands on the table."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.evaluate(MARK)
    page.locator(f"#remove-{entry.pk}").click()
    page.locator(f"#remove-confirm-{entry.pk}").click()
    expect(page.locator(f"#remove-dialog-{entry.pk}")).to_have_count(0)
    expect(page.locator("#admins-table")).not_to_contain_text(OTHER)
    expect(page.locator("#admins-result")).to_have_text(
        "Removed. That address can no longer sign in."
    )
    expect(page.locator("#admins-table")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"
    assert not AllowlistEntry.objects.filter(address=OTHER).exists()


def test_unlink_account_asks_first_then_unlinks(settings_page, app):
    """Unlink account confirms in its dialog, then the row says it links at
    the next sign-in, and focus stays on the row."""
    page = settings_page
    entry = other(bound=True)
    visit(page, app.url(ADMINS))
    page.locator(f"#unlink-{entry.pk}").click()
    dialog = page.locator(f"#unlink-dialog-{entry.pk}")
    expect(dialog.get_by_role("heading")).to_have_text(
        f"Unlink the account of {OTHER}?"
    )
    dialog.get_by_role("button", name="Unlink account").click()
    row = page.locator("tr").filter(has_text=OTHER)
    expect(row).to_contain_text("Links at next sign-in")
    expect(page.locator("#admins-result")).to_contain_text("Unlinked.")
    expect(page.locator(f"#remove-{entry.pk}")).to_be_focused()
    entry.refresh_from_db()
    assert not entry.bound


def test_remove_on_the_last_administrator_is_unavailable_with_its_reason(
    settings_page, app
):
    """UI-R-013: visible, focusable, unavailable, its reason as its
    description; pressing it opens nothing and sends nothing."""
    page = settings_page
    visit(page, app.url(ADMINS))
    entry = AllowlistEntry.objects.get()
    button = page.locator(f"#remove-{entry.pk}")
    expect(button).to_be_visible()
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(button).to_have_accessible_description(
        "The last administrator can't be removed: add another administrator first."
    )
    posts = record(page, "POST", "/settings/administrators/")
    button.click(force=True)
    page.wait_for_timeout(300)
    expect(page.locator(f"#remove-dialog-{entry.pk}")).to_be_hidden()
    assert posts == []


def test_a_row_action_keeps_the_address_typed_in_add(settings_page, app):
    """Remove swaps the whole section, Add's field too: the address typed
    there and not added yet comes back, still unsaved (Add available, and
    leaving still asks first)."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator("#s-admin-address").fill("typed@example.org")
    page.locator(f"#remove-{entry.pk}").click()
    page.locator(f"#remove-confirm-{entry.pk}").click()
    expect(page.locator("#admins-table")).not_to_contain_text(OTHER)
    expect(page.locator("#s-admin-address")).to_have_value("typed@example.org")
    expect(page.locator("#add-admin")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#add-status")).to_have_text("")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.dismiss()))
    page.close(run_before_unload=True)
    page.wait_for_timeout(300)
    assert asked == ["beforeunload"]
    assert not AllowlistEntry.objects.filter(address="typed@example.org").exists()


def test_a_restored_provider_choice_shows_its_own_fields(settings_page, app):
    """A browser may restore Microsoft Entra's radio without an event (as
    Firefox does); on showing the page again its fields are the ones shown
    and sent (UI-R-014), and Save follows."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    page.evaluate("document.getElementById('s-kind-entra').checked = true")
    page.evaluate(
        "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
    )
    tenant = page.locator("#s-tenant")
    expect(tenant).to_be_visible()
    expect(tenant).to_be_enabled()
    expect(page.get_by_text("Application (client) ID", exact=True)).to_be_visible()
    expect(page.get_by_text("Client ID", exact=True)).to_be_hidden()
    expect(page.locator("#s-redirect")).to_have_value(
        app.url("/sign-in/entra/callback/")
    )
    expect(page.locator("#provider-save")).not_to_have_attribute(
        "aria-disabled", "true"
    )


# Each section's (page, field, new value, Save).
REFILLED = {
    "administrators": (ADMINS, "s-admin-address", "a@b.org", "add-admin"),
    "sign-in": (SIGN_IN, "s-client-id", "another", "provider-save"),
    "parish": (PARISH, "s-tz", "America/Denver", "timezone-save"),
    "jobs": (JOBS, "s-drain", "30", "jobs-save"),
    "logs": (LOGS, "s-log-age", "77", "logs-save"),
}


@pytest.mark.parametrize("section", list(REFILLED))
def test_save_follows_fields_refilled_as_the_page_shows(settings_page, app, section):
    """A browser may refill a field on Back after the script first ran,
    without an event, also on a page not kept in the back/forward cache:
    Save follows once the page shows (UI-R-013)."""
    page = settings_page
    url, field, value, save = REFILLED[section]
    visit(page, app.url(url))
    button = page.locator(f"#{save}")
    expect(button).to_have_attribute("aria-disabled", "true")
    refill(page, f"#{field}", value)
    expect(button).not_to_have_attribute("aria-disabled", "true")


def test_an_unknown_time_zone_is_asked_for_and_saved_at_once(settings_page, app):
    """With a saved zone that the server doesn't know, the select shows no
    zone as if it were the saved one; the first of the list can be chosen and
    saved straight away (#4512)."""
    page = settings_page
    CoreSettings.objects.update(timezone="America/Nowhere")
    visit(page, app.url(PARISH))
    select = page.locator("#s-tz")
    button = page.locator("#timezone-save")
    expect(select.locator("option:checked")).to_have_text("Choose the time zone")
    expect(button).to_have_attribute("aria-disabled", "true")
    select.select_option("America/New_York")
    expect(button).not_to_have_attribute("aria-disabled", "true")
    button.click()
    expect(page.locator("#timezone-region")).to_contain_text("Saved. Schedules run in")
    expect(select).to_have_value("America/New_York")
    expect(select.locator('option[value=""]')).to_have_count(0)
    assert CoreSettings.load().timezone == "America/New_York"


def test_a_section_is_read_only_while_its_save_is_out(settings_page, app):
    """UI-R-010: the answer replaces the section, so nothing in it can be
    edited (or acted on) while the request is out; afterwards the new
    section is editable again, with nothing typed lost."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    held = hold_posts(page, "/settings/administrators/add/")
    field = page.locator("#s-admin-address")
    field.fill("new@example.org")
    page.locator("#add-admin").click()
    expect(page.locator("#add-admin")).to_have_attribute("aria-busy", "true")
    expect(field).not_to_be_editable()
    field.press("x")
    expect(field).to_have_value("new@example.org")
    expect(page.locator(f"#remove-{entry.pk}")).to_have_js_property("inert", True)
    expect(page.locator("#add-admin")).to_have_js_property("inert", False)
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator("#admins-table")).to_contain_text("new@example.org")
    expect(field).to_be_editable()
    expect(field).to_have_value("")
    expect(page.locator(f"#remove-{entry.pk}")).to_have_js_property("inert", False)


# Two holds of one section through the shared helper (sync.js holdFields),
# released in the order given, then the first one again: the address
# field's read-only state after each step.
OVERLAP = """first => {
  const sync = window.ParishKitSync;
  const field = document.getElementById("s-admin-address");
  const holds = [sync.hold(field.form, null), sync.hold(field.form, null)];
  const order = first === "first" ? [0, 1] : [1, 0];
  const seen = [field.readOnly];
  sync.release(holds[order[0]]);
  seen.push(field.readOnly);
  sync.release(holds[order[0]]);
  seen.push(field.readOnly);
  sync.release(holds[order[1]]);
  seen.push(field.readOnly);
  return seen;
}"""


@pytest.mark.parametrize("first", ["first", "second"])
def test_overlapping_holds_release_only_together(settings_page, app, first):
    """Requests out together may hold the same field: it stays held until
    the last of them is answered, whichever is answered first, and
    releasing one twice takes nothing from the other (round-6 B1)."""
    visit(settings_page, app.url(ADMINS))
    assert settings_page.evaluate(OVERLAP, first) == [True, True, True, False]


def test_a_field_read_only_before_a_hold_stays_so(settings_page, app):
    """A property set before any hold (the page's own) is never cleared
    by a release."""
    visit(settings_page, app.url(ADMINS))
    assert settings_page.evaluate(
        """() => {
          const sync = window.ParishKitSync;
          const field = document.getElementById("s-admin-address");
          field.readOnly = true;
          const one = sync.hold(field.form, null);
          const two = sync.hold(field.form, null);
          sync.release(one);
          sync.release(two);
          sync.release([[field, "readOnly"]]);
          return field.readOnly;
        }"""
    )


def test_a_held_choice_cannot_change_through_its_label(settings_page, app):
    """UI-R-010: while a save is out, a choice is held with its label too
    (a click on an inert radio's label would still check it), so the
    choice sent is the one saved, and the one shown afterwards."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    held = hold_posts(page, SIGN_IN)
    page.locator("#s-client-id").fill("changed-client-id")
    page.locator("#s-secret").fill("changed-client-secret")
    page.locator("#provider-save").click()
    expect(page.locator("#s-kind-google")).to_have_js_property("inert", True)
    page.get_by_text("Microsoft Entra", exact=True).click(force=True)
    expect(page.locator("#s-kind-google")).to_be_checked()
    expect(page.locator("#s-kind-entra")).not_to_be_checked()
    assert len(held) == 1
    assert f'name="kind"\r\n\r\n{GOOGLE}\r\n' in held[0].request.post_data
    held[0].continue_()
    expect(page.locator("#provider-status")).to_contain_text("Saved.")
    expect(page.locator("#s-kind-google")).to_be_checked()
    provider = IdentityProvider.current()
    assert (provider.kind, provider.client_id) == (GOOGLE, "changed-client-id")


def test_a_section_refused_without_a_swap_is_editable_again(
    settings_page, app, settings, tmp_path
):
    """A save refused without replacing the section (an update started
    while it was out) gives every control back, and the edit stays."""
    page = settings_page
    visit(page, app.url(PARISH))
    held = hold_posts(page, PARISH)
    select = page.locator("#s-tz")
    select.select_option("America/Denver")
    page.locator("#timezone-save").click()
    expect(select).to_have_js_property("inert", True)
    flag(settings, tmp_path)
    held[0].continue_()
    expect(page.locator("#timezone-status")).to_contain_text("Changes are paused")
    expect(select).to_have_js_property("inert", False)
    expect(select).to_have_value("America/Denver")
    assert CoreSettings.load().timezone == ""


def test_a_second_press_while_removing_sends_nothing_and_keeps_the_outcome(
    settings_page, app
):
    """A second press of the dialog's Remove while its request is out is
    refused: one request goes, and the outcome stays under the list."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    held = hold_posts(page, f"/settings/administrators/{entry.pk}/remove/")
    page.locator(f"#remove-{entry.pk}").click()
    confirm = page.locator(f"#remove-confirm-{entry.pk}")
    confirm.click()
    expect(confirm).to_have_attribute("aria-busy", "true")
    confirm.click(force=True)
    confirm.press("Enter")
    page.wait_for_timeout(300)
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator("#admins-table")).not_to_contain_text(OTHER)
    expect(page.locator("#admins-result")).to_have_text(
        "Removed. That address can no longer sign in."
    )
    page.wait_for_timeout(300)
    expect(page.locator("#admins-result")).to_have_text(
        "Removed. That address can no longer sign in."
    )
    assert len(held) == 1


def test_add_administrator_in_place(settings_page, app):
    """Add is unavailable until an address is typed, then adds in place."""
    page = settings_page
    visit(page, app.url(ADMINS))
    add = page.locator("#add-admin")
    expect(add).to_have_attribute("aria-disabled", "true")
    page.locator("#s-admin-address").fill("New@Example.org")
    expect(add).not_to_have_attribute("aria-disabled", "true")
    add.click()
    expect(page.locator("#admins-table")).to_contain_text("new@example.org")
    expect(page.locator("#add-status")).to_contain_text("Added.")
    expect(page.locator("#s-admin-address")).to_have_value("")
    expect(page.locator("#add-admin")).to_be_focused()


def test_a_dialog_refused_by_an_update_stays_open(
    settings_page, app, settings, tmp_path
):
    """An update starting while the dialog is open: the refusal shows on
    the dialog's line, the dialog stays, and Cancel works again."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator(f"#remove-{entry.pk}").click()
    flag(settings, tmp_path)
    page.locator(f"#remove-confirm-{entry.pk}").click()
    dialog = page.locator(f"#remove-dialog-{entry.pk}")
    expect(page.locator(f"#remove-status-{entry.pk}")).to_contain_text(
        "Changes are paused"
    )
    expect(dialog).to_be_visible()
    barrier_shown(page)
    cancel = dialog.get_by_role("button", name="Cancel")
    expect(cancel).not_to_have_attribute("aria-disabled", "true")
    cancel.click()
    expect(dialog).to_be_hidden()
    assert AllowlistEntry.objects.filter(address=OTHER).exists()


def test_cancel_after_a_dialog_closed_twice_mid_request_returns_to_the_row(
    settings_page, app, settings, tmp_path
):
    """Escape twice while Remove's request is out (a browser closes a modal
    on the second whatever "cancel" said; sync.js opens it again), then a
    refusal: the dialog stays open, and Cancel still gives focus back to
    the row's button (UI-R-032; one focus owner, sync.js's, by key)."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    held = hold_posts(page, "/settings/administrators/")
    page.locator(f"#remove-{entry.pk}").click()
    page.locator(f"#remove-confirm-{entry.pk}").click()
    dialog = page.locator(f"#remove-dialog-{entry.pk}")
    expect(dialog).to_be_visible()
    assert len(held) == 1
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    # Where the engine's second Escape didn't close it, close it as that
    # one does (whatever "cancel" said).
    page.evaluate(f"document.getElementById('remove-dialog-{entry.pk}').close()")
    page.wait_for_timeout(100)
    expect(dialog).to_be_visible()
    flag(settings, tmp_path)
    held[0].continue_()
    expect(page.locator(f"#remove-status-{entry.pk}")).to_contain_text(
        "Changes are paused"
    )
    expect(dialog).to_be_visible()
    barrier_shown(page)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(f"#remove-{entry.pk}")).to_be_focused()
    assert AllowlistEntry.objects.filter(address=OTHER).exists()


# ---- Maintenance (UI-R-013) -------------------------------------------------


def test_every_change_is_locked_during_an_update_and_recovers(
    settings_page, app, settings, tmp_path
):
    """While an update installs, each Settings control is unavailable with
    the update's reason; when it ends they recover in place, Save back to
    "No changes to save". Every section's page is open, each in its tab,
    so they all wait for one update."""
    page = settings_page
    entry = other()
    flag(settings, tmp_path)
    saves = []
    for url, name in ((SIGN_IN, "provider"), (PARISH, "timezone"), (LOGS, "logs")):
        tab = page.context.new_page()
        visit(tab, app.url(url))
        save, line = tab.locator(f"#{name}-save"), tab.locator(f"#{name}-status")
        expect(save).to_have_attribute("aria-disabled", "true")
        expect(line).to_have_text(MAINTENANCE)
        saves.append((save, line))
    visit(page, app.url(ADMINS))
    me = AllowlistEntry.objects.get(address="admin@example.org")
    controls = {
        "#add-admin": "#add-status",
        f"#remove-{entry.pk}": "#admins-line",
        f"#unlink-{me.pk}": "#admins-line",
    }
    for control, line in controls.items():
        expect(page.locator(control)).to_have_attribute("aria-disabled", "true")
        expect(page.locator(line)).to_have_text(MAINTENANCE)
    posts = record(page, "POST", "/settings/")
    page.locator(f"#remove-{entry.pk}").click(force=True)
    page.wait_for_timeout(300)
    expect(page.locator(f"#remove-dialog-{entry.pk}")).to_be_hidden()
    assert posts == []
    settings.SYNC_MAINTENANCE_FILE.unlink()
    # The watch's first read comes after about 10 s.
    expect(page.locator(".maintenance-notice")).to_have_count(0, timeout=20000)
    expect(page.locator(f"#remove-{entry.pk}")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    expect(page.locator("#admins-line")).to_have_text("")
    for save, line in saves:
        expect(line).to_have_text("No changes to save.", timeout=20000)
        expect(save).to_have_attribute("aria-disabled", "true")


# ---- axe (UI-A-002) ---------------------------------------------------------

WIDTHS = (1440, 320)
SCHEMES = ("light", "dark")


def show_refused(page):
    """A refused provider save: marks and the error summary."""
    page.locator("#s-client-id").fill("")
    page.locator("#provider-save").click()
    expect(page.locator("#provider-region .error-summary")).to_be_visible()


def show_stale(page):
    """An out-of-date time zone save."""
    settings = CoreSettings.load()
    settings.timezone = "America/Chicago"
    settings.save()
    page.locator("#s-tz").select_option("America/Denver")
    page.locator("#timezone-save").click()
    expect(page.locator("#timezone-region .error-summary")).to_be_visible()


def show_dialog(page):
    """The Remove dialog, open."""
    entry = AllowlistEntry.objects.get(address=OTHER)
    page.locator(f"#remove-{entry.pk}").click()
    expect(page.locator(f"#remove-dialog-{entry.pk}")).to_be_visible()


def show_failed_test(page):
    """A test message that Google didn't take, with its longest words."""
    page.locator("#mail-test").click()
    expect(page.locator("#mail-test-status-outcome")).to_contain_text("gmail.send")


# Each state's page and what shows it. Every other section's page as it
# opens is in test_axe.py.
STATES = {
    "sign-in": (SIGN_IN, None),
    "refused": (SIGN_IN, show_refused),
    "out-of-date": (PARISH, show_stale),
    "remove-dialog": (ADMINS, show_dialog),
    "maintenance": (ADMINS, None),
    "email-account": (EMAIL, show_failed_test),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_settings_states_have_no_axe_violations(
    browser_engine,
    app,
    axe_source,
    settings,
    tmp_path,
    monkeypatch,
    state,
    width,
    scheme,
):
    """Each Settings state, at each width, in each scheme."""
    app.configure_provider()
    other(bound=True)
    if state == "maintenance":
        flag(settings, tmp_path)
    if state == "email-account":
        send_from(monkeypatch, "not_allowed")
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        url, show = STATES[state]
        visit(page, app.url(url))
        if show:
            show(page)
        # No page scrolls sideways (only the table, inside its frame).
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


# ---- Back from the back/forward cache (Sync UI spec) -----------------------------

HINT = "Saving signs every administrator out, you included."


def save_holding_the_focused_choice(page, app):
    """Time zone's Save out (held back) while its choice has focus: the
    section's hold (settings.js, through sync.js's hold) makes the choice
    inert, so the hold took focus. Returns once the browser has dropped
    focus to the body."""
    visit(page, app.url(PARISH))
    held = hold_posts(page, PARISH)
    choice = page.locator("#s-tz")
    choice.select_option("America/Denver")
    choice.focus()
    # Save sends it (its submitter, so its line says what happens) while
    # focus stays on the choice, as when a script or assistive technology
    # presses Save.
    page.evaluate(
        "document.getElementById('s-tz').form"
        ".requestSubmit(document.getElementById('timezone-save'))"
    )
    expect(choice).to_have_attribute("inert", "")
    assert len(held) == 1
    expect(page.locator("body")).to_be_focused()
    return choice


def lose_the_save(page):
    """The page comes back from the cache; the save ends lost, and a task
    later sync.js has applied its focus rule to every hold that was out."""
    page.evaluate(PAGESHOW)
    expect(page.locator("#timezone-status")).to_contain_text(LOST)
    page.evaluate(AFTER_A_TASK)


def test_focus_the_sections_hold_took_goes_back(settings_page, app):
    """Focus a Settings section's hold took goes back to its control, by
    its key, when the save is lost to the back/forward cache: sync.js's
    rule for every hold, settings.js giving none back itself (review r9
    M1 b)."""
    choice = save_holding_the_focused_choice(settings_page, app)
    lose_the_save(settings_page)
    expect(choice).to_be_focused()


def test_focus_moved_after_the_sections_hold_stays(settings_page, app):
    """A press after the hold took focus (on the sidebar's empty space,
    leaving focus on the body) means the person put focus there: after
    the lost save it stays (review r9 M1 a)."""
    page = settings_page
    save_holding_the_focused_choice(page, app)
    side = page.locator("aside.sidebar")
    side.click(position={"x": 4, "y": side.bounding_box()["height"] - 4})
    before = page.evaluate(ACTIVE)
    lose_the_save(page)
    assert page.evaluate(ACTIVE) == before == "body"


def test_a_provider_save_out_when_the_page_comes_back_says_so_once(settings_page, app):
    """The provider's Save is out when the page comes back: after every
    pageshow listener (sync.js's ends the request; settings.js's own
    gates Save again and sets the hint) its line says it didn't finish,
    once: the hint never replaces an outcome. Save is available again,
    focus stays on it and nothing moves; the person's next edit is their
    next step, and the hint shows again."""
    page = settings_page
    visit(page, app.url(SIGN_IN))
    page.locator("#s-client-id").fill("another-client")
    status = page.locator("#provider-status")
    expect(status).to_have_text(HINT)
    held = hold_posts(page, "/settings/")
    still = ["#provider-save", "#s-client-id", "#s-secret"]
    before = where(page, still)
    page.locator("#provider-save").click()
    expect(status).to_have_text("Saving…")
    assert len(held) == 1
    words = back_from_cache(page, "#provider-status", still, before)
    assert words.startswith(LOST), words
    expect(page.locator("#provider-save")).to_be_focused()
    expect(page.locator("#provider-save")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    # The person's next edit: the outcome goes and the hint shows again.
    page.locator("#s-client-id").fill("third-client")
    expect(status).to_have_text(HINT)


def test_a_dialog_request_out_when_the_page_comes_back_says_so_once(settings_page, app):
    """Remove's request is out when the page comes back: its dialog stays
    open, its line says the request didn't finish, once, after every
    pageshow listener; Cancel (sync.js's, data-dialog-close) is available
    again, focus stays on the confirm button and nothing moves."""
    page = settings_page
    entry = other()
    visit(page, app.url(ADMINS))
    page.locator(f"#remove-{entry.pk}").click()
    held = hold_posts(page, "/settings/")
    confirm = page.locator(f"#remove-confirm-{entry.pk}")
    still = [
        f"#remove-confirm-{entry.pk}",
        f"#remove-dialog-{entry.pk} .dialog-footer button[type=button]",
    ]
    before = where(page, still)
    confirm.click()
    dialog = page.locator(f"#remove-dialog-{entry.pk}")
    cancel = dialog.get_by_role("button", name="Cancel")
    expect(cancel).to_have_attribute("data-unavailable", "busy")
    assert len(held) == 1
    back_from_cache(page, f"#remove-status-{entry.pk}", still, before)

    expect(dialog).to_be_visible()
    expect(confirm).to_be_focused()
    expect(cancel).not_to_have_attribute("aria-disabled", "true")
    cancel.click()
    expect(dialog).to_be_hidden()
