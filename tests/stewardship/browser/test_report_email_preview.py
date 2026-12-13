"""A report email's Preview in the browser (#1786, #2035).

A row's Preview and the editor's Preview open the review dialog "Preview —
not sent" with the server's answer (routed here): it has no Apply, a Close
button, the subject and recipients, and the email under a binary choice
Email | Plain text that switches in place, focus kept on the segment. The
dialog fits a 320 px phone without a page scroll, and neither it nor the
page has an accessibility violation, in light and dark, with a real
Daily-shaped and Weekly-shaped email: the email's panel keeps the light
colours in dark, so its headings, links and table headers stay readable.
"""

from io import BytesIO

import pytest

from .report_email_editor_components import EDIT
from .report_emails_components import PAGE, PREVIEW_IMAGE, RENDER, preview_answer
from .test_components import axe_violations
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def _png():
    """A small chart stand-in, served for the preview's image address."""
    from PIL import Image

    data = BytesIO()
    Image.new("RGB", (600, 200), "white").save(data, format="PNG")
    return data.getvalue()


def serve(page, component_origin, path, answer):
    """Route a Preview post at ``path`` to ``answer``, and its image."""
    image = _png()
    page.route(
        component_origin + path,
        lambda route: route.fulfill(status=200, body=answer, content_type="text/html"),
    )
    page.route(
        component_origin + PREVIEW_IMAGE,
        lambda route: route.fulfill(status=200, body=image, content_type="image/png"),
    )


# What each shape's plain text says, which the Plain text view shows.
TEXT = {"weekly": "Please call us.", "daily": "Response funnel (Families)"}
# The email's panel, its first heading and its first link (not the closing
# button, which keeps the portal button's colours) beside the same parts
# of a probe in the light scheme: a panel with the email's classes, its
# colour scheme set light on itself, placed after it, so the probe reads
# the page's light tokens (the classic ones on the classic editor, the
# family's on the converted Report emails page) whatever the page's
# scheme. Each part's own inline colour is returned too ("" when the page
# dropped it).
LIGHT_LOOK = """(email) => {
    const probe = document.createElement("div");
    probe.className = email.className;
    probe.style.setProperty("color-scheme", "light");
    probe.innerHTML = '<h2>Heading</h2><p><a href="#probe">Link</a></p>';
    email.after(probe);
    const parts = (root) => [
      root,
      root.querySelector("h2"),
      root.querySelector("a:not(td[bgcolor] > a)"),
    ];
    const looks = parts(email).map((node, index) => {
      const style = getComputedStyle(node);
      const light = getComputedStyle(parts(probe)[index]);
      return {
        look: [style.backgroundColor, style.color],
        light: [light.backgroundColor, light.color],
        own: node.style.color,
      };
    });
    probe.remove();
    return looks;
}"""


def check_light_email(email):
    """The email is drawn as in the light scheme whatever the page's: its
    panel has the light probe's background and text, and its heading and
    link the light probe's colour, unless the page kept the email's own
    inline colour for them (the Preview's answer is put in the dialog by
    script, and an engine that keeps inline styles there shows the
    email's own colours, which are the light design tokens too)."""
    panel, heading, link = email.evaluate(LIGHT_LOOK)
    assert panel["look"] == panel["light"]
    for part in (heading, link):
        assert part["look"][1] in {part["light"][1], part["own"]}


def check_dialog(page, dialog, shape="weekly"):
    """The dialog's look and its Email | Plain text pair, in place."""
    from playwright.sync_api import expect

    visible(dialog.get_by_role("heading", name="Preview — not sent"))
    # No Apply: a preview changes nothing.
    expect(dialog.locator("[data-confirm-accept]")).to_be_hidden()
    expect(dialog.get_by_role("button", name="Close")).to_be_visible()
    name = "Daily report" if shape == "daily" else "Weekly report"
    expect(dialog.locator("[data-preview-subject]")).to_contain_text(name)
    recipients = dialog.locator("[data-preview-recipients]")
    expect(recipients).to_contain_text("All Administrators (2 people)")
    expect(recipients).to_contain_text("council@example.org")
    email = dialog.locator("[data-preview-email]")
    text = dialog.locator("[data-preview-text]")
    expect(email).to_be_visible()
    expect(text).to_be_hidden()
    check_light_email(email)
    plain = dialog.get_by_role("button", name="Plain text")
    box = plain.bounding_box()
    # By keyboard: WebKit's click gives a button no focus.
    plain.focus()
    page.keyboard.press("Enter")
    expect(text).to_be_visible()
    expect(email).to_be_hidden()
    assert plain.get_attribute("aria-pressed") == "true"
    assert dialog.get_by_role("button", name="Email").get_attribute("aria-pressed") == (
        "false"
    )
    # The pressed view has the segmented look's chosen state, which the
    # other lacks (Binary choices; stewardship-mail.css on the converted
    # Report emails page, #2771).
    look = "node => getComputedStyle(node).backgroundColor"
    assert plain.evaluate(look) != (
        dialog.get_by_role("button", name="Email").evaluate(look)
    )
    # The pair stays put and keeps the focus (no layout shift).
    assert plain.bounding_box() == box
    assert plain.evaluate("node => node === document.activeElement")
    expect(text).to_contain_text(TEXT[shape])
    dialog.get_by_role("button", name="Email").click()
    expect(email).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("shape", ["weekly", "daily"])
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1280])
def test_a_rows_preview_opens_the_dialog(
    page, component_origin, axe_source, width, scheme, shape
):
    """The row's Preview opens "Preview — not sent", which closes back to it;
    axe passes on both views, the email and its plain text."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    serve(page, component_origin, RENDER, preview_answer(shape=shape))
    page.goto(component_origin + PAGE)
    opener = page.get_by_role("button", name="Preview Weekly report")
    visible(opener)
    opener.click()
    dialog = page.locator("#report-preview-dialog")
    check_dialog(page, dialog, shape)
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Plain text").click()
    visible(dialog.locator("[data-preview-text]"))
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Close").click()
    assert not dialog.evaluate("dialog => dialog.open")
    assert opener.evaluate("node => node === document.activeElement")


# The open dialog's width in rem, the vertical gap in px between each
# shown part of its answer and the next (notices, recipients, Email |
# Plain text, the email), and how far the email scrolls sideways.
DIALOG_ROOM = """(dialog) => {
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const parts = [...dialog.querySelector('[data-review-body]').children]
    .filter((el) => el.checkVisibility());
  const gaps = parts.slice(1).map((el, i) => Math.round(
    el.getBoundingClientRect().top - parts[i].getBoundingClientRect().bottom));
  const email = dialog.querySelector('[data-preview-email]');
  return {
    width: dialog.getBoundingClientRect().width / rem,
    gaps,
    sideways: email.scrollWidth - email.clientWidth,
  };
}"""


def check_room(dialog):
    """At a laptop width the dialog is wider than every other review
    dialog's 44rem, so the email's desktop layout fits without
    scrolling sideways, and the answer's parts stand apart."""
    room = dialog.evaluate(DIALOG_ROOM)
    assert room["width"] > 44
    assert room["sideways"] == 0
    assert len(room["gaps"]) >= 2 and min(room["gaps"]) > 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_preview_is_wide_at_a_laptop_width(page, component_origin, scheme):
    """At 1366 px the row's Preview is up to 64rem wide, its email does
    not scroll sideways, and its parts have room between them (#2771: the
    answer's root is not copied into the dialog, so the rules key on the
    email inside it)."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1366, "height": 900})
    serve(page, component_origin, RENDER, preview_answer())
    page.goto(component_origin + PAGE)
    page.get_by_role("button", name="Preview Weekly report").click()
    dialog = page.locator("#report-preview-dialog")
    visible(dialog.locator("[data-preview-email]"))
    check_room(dialog)


def test_preview_is_offered_while_a_send_is_in_progress(page, component_origin):
    """Preview reads only, so a busy row still offers it."""
    page.goto(component_origin + PAGE)
    busy = page.get_by_role("button", name="Preview Finance council report")
    visible(busy)
    assert busy.get_attribute("aria-disabled") is None


@pytest.mark.parametrize("width", [320, 1280])
def test_the_editor_previews_the_form_as_it_is(
    page, component_origin, axe_source, width
):
    """Edit's Preview needs no change, posts render=yes and opens its own
    dialog, never the review's, wide at a laptop width."""
    page.set_viewport_size({"width": width, "height": 900})
    posted = []

    def answer(route):
        """Answer the Preview post, keeping what it sent."""
        posted.append(route.request.post_data or "")
        route.fulfill(status=200, body=preview_answer(), content_type="text/html")

    page.route(component_origin + "/admin/mail/report-emails/" + "*/", answer)
    page.route(
        component_origin + PREVIEW_IMAGE,
        lambda route: route.fulfill(status=200, body=_png(), content_type="image/png"),
    )
    page.goto(component_origin + EDIT)
    preview = page.get_by_role("button", name="Preview", exact=True)
    visible(preview)
    preview.click()
    dialog = page.locator("#report-preview-dialog")
    if width == 1280:
        check_room(dialog)
    check_dialog(page, dialog)
    assert not page.locator("#report-review").evaluate("dialog => dialog.open")
    assert posted and "render=yes" in posted[0] and "action=preview" in posted[0]
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_updating_and_testing_notices(page, component_origin, axe_source, scheme):
    """The answer says when its figures are Updating and when Testing would
    send every message to the Testing recipient, the Testing line a warning
    (ui-conventions "Notices"; #2999), axe-clean in either scheme."""
    serve(page, component_origin, RENDER, preview_answer(updating=True, testing=True))
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + PAGE)
    page.get_by_role("button", name="Preview Weekly report").click()
    dialog = page.locator("#report-preview-dialog")
    visible(dialog.get_by_text("Updating —", exact=False))
    testing = dialog.locator(".notice", has_text="Testing mode:")
    visible(testing)
    assert testing.evaluate("n => n.className") == "notice notice-warning"
    assert axe_violations(page, axe_source) == []


if __name__ == "__main__" or "settings.database_test" in " ".join(
    __import__("sys").argv
):
    raise RuntimeError("BREAK-3159-04")
