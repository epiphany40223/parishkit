"""Share options, Campaign images and the WorkGroup page converted (#2774).

A5c part 4 of #2420: Share options, Campaign images (with the upload's
error re-render) and the No-reminders WorkGroup stand on admin-page.html in
the family look. Each state here loads no ui-v1.css or stepper-v1.css, fits
1366 and 320 px with no sideways page scroll (UI-R-030), passes axe in light
and dark (UI-A-002), keeps the heading the base draws with its About panel
first after it (Share options has none), and keeps a family notice's icon
beside its text. A refused field says why under its box. Each review
dialog (Share options' compact review, a Campaign image's upload and its
removal, the WorkGroup's confirmation) opens inside the window at the review
width, its title and buttons in view, and passes axe; a Campaign image sits
on a light plate in dark. Their behaviour (the change and complete gates,
the reviews and Apply in place, the direct saves inside the wizard, the
slots' reserved lines) is the existing browser and database tests',
unchanged.
"""

import io

import pytest

from . import artwork_components as artwork
from . import option_page_components as refused
from . import reminder_workgroup_components as workgroup
from . import settings_components as share
from . import stepper_components as stepper
from .review_helpers import answer_reviews
from .test_admin_notices import open_page
from .test_artwork_dialog import refuse_welcome, upload_banner
from .test_components import axe_violations
from .waits import available, eventually, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def transparent_png(width=8, height=8):
    """A PNG of ``width`` by ``height`` pixels with a transparent right half,
    as a logo drawn on no backing."""
    from PIL import Image

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    image.paste((20, 20, 20, 255), (0, 0, width // 2, height))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture(autouse=True)
def images(page):
    """Serve every campaign image the pages draw (the fixture server has no
    files), so a state loads with no refused request."""
    body = transparent_png()
    page.route(
        lambda url: "/branding/" in url or "/logos/assets/" in url,
        lambda route: route.fulfill(status=200, content_type="image/png", body=body),
    )


SHARE = "Share options"
IMAGES = "Campaign images"
WORKGROUP = "No-reminders WorkGroup"
# Each page state and its heading.
PAGES = {
    share.SHARE: SHARE,
    share.SHARE_LIVE: SHARE,
    share.SHARE_REFUSED: SHARE,
    share.SHARE_DUPLICATE: SHARE,
    share.SHARE_SETTLED: SHARE,
    share.SHARE_TABLE: SHARE,
    share.SHARE_TABLE_LOCKED: SHARE,
    share.SHARE_EMPTY: SHARE,
    stepper.PATH: SHARE,
    stepper.DIRECT: SHARE,
    artwork.PAGE: IMAGES,
    artwork.SETTLED: IMAGES,
    artwork.STEP: IMAGES,
    artwork.STEP_SETTLED: IMAGES,
    refused.ARTWORK_REFUSED: IMAGES,
    refused.ARTWORK_MISSING: IMAGES,
    "/reminder-workgroup-found": WORKGROUP,
    "/reminder-workgroup-missing": WORKGROUP,
    "/reminder-workgroup-off": WORKGROUP,
    workgroup.SETTLED: WORKGROUP,
    workgroup.REFUSED: WORKGROUP,
}
# The pages with no About panel: the No-reminders WorkGroup lost its panel
# to its help topic (#3196).
NO_ABOUT = {SHARE, WORKGROUP}

# The page's own layout, as test_content_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's, the heading, whether the About
# panel (after any refused form's summary) follows the page header, each
# family notice whose icon is not beside its text, and, with the stepper,
# whether its action row's primary sits at the row's end.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const after = header.nextElementSibling;
  const apart = [...document.querySelectorAll('.options-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const row = document.querySelector('#campaign-step-actions');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    next: (after?.matches('[data-error-summary]') ? after.nextElementSibling : after)
      ?.matches('details[data-about-page]') ?? false,
    apart,
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "apart": [],
    "primaryAtEnd": True,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_an_option_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading and the About panel right after it; a notice's
    icon stays beside its text at 320 px too, and the stepper's primary
    keeps the action row's end (UI-R-040)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    heading = PAGES[path]
    assert page.evaluate(LAYOUT) == EXPECTED | {
        "heading": heading,
        "next": heading not in NO_ABOUT,
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each refused field's reserved error line (in the box's own group, or in
# its row of Share options' table) and the box: the line with its words must
# start under the box, so the label sits on its box (UI-R-011).
UNDER = """(id) => {
  const box = document.getElementById(id);
  const line = document.getElementById(id + '_error')?.closest('.field-error-line')
    ?? box.parentElement.querySelector(':scope > .errorlist');
  return {
    said: line.textContent.trim().length > 0,
    under: line.getBoundingClientRect().top >= box.getBoundingClientRect().bottom - 0.5,
  };
}"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("path", "field"),
    [
        (refused.ARTWORK_REFUSED, "id_welcome_image"),
        (share.SHARE_REFUSED, "id_options-0-label"),
        (share.SHARE_DUPLICATE, "id_options-1-short_label"),
    ],
)
def test_a_refused_field_says_why_under_its_box(
    page, component_origin, path, field, width
):
    """A refusal drawn again with the page (Campaign images' upload error
    re-render, a refused share option) says why on the field's reserved line
    under its box."""
    open_page(page, component_origin, path, width=width)
    assert page.evaluate(UNDER, field) == {"said": True, "under": True}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_refused_upload_fits_in_place(
    page, component_origin, axe_source, width, scheme
):
    """A refused upload, said in place, marks the slot's field in the
    danger colour and says why on the slot's reserved status line; the page
    still fits, with no sideways scroll, and passes axe."""
    problems = open_page(
        page, component_origin, artwork.PAGE, width=width, scheme=scheme
    )
    refuse_welcome(page)
    field = page.locator("#id_welcome_image")
    assert field.get_attribute("aria-invalid") == "true"
    found = field.evaluate(
        """(field) => {
          const probe = document.createElement('div');
          probe.style.borderColor = 'var(--danger)';
          field.parentElement.append(probe);
          const danger = getComputedStyle(probe).borderTopColor;
          probe.remove();
          return {border: getComputedStyle(field).borderTopColor, danger};
        }"""
    )
    assert found["border"] == found["danger"]
    layout = page.evaluate(LAYOUT)
    assert layout["sideways"] is False and layout["past"] == []
    assert axe_violations(page, axe_source) == []
    # The refused upload's own 400 is expected; nothing else may fail.
    assert [p for p in problems if "/admin/campaign/images/welcome/" not in p] == []


# A dialog's place, whether its parts are in view, and its images' plates.
DIALOG = """(dialog) => {
  const box = dialog.getBoundingClientRect();
  const inView = (el) => {
    const r = el.getBoundingClientRect();
    return r.top >= box.top && r.bottom <= box.bottom
      && r.top >= 0 && r.bottom <= window.innerHeight;
  };
  return {
    left: box.left, right: box.right, width: box.width,
    title: inView(dialog.querySelector('h2')),
    apply: inView(dialog.querySelector('[data-confirm-accept]')),
    cancel: inView(dialog.querySelector('[data-confirm-cancel]')),
  };
}"""


def open_review(page, origin, which, width, scheme):
    """Open ``which`` page's review dialog at ``width`` in ``scheme``; returns
    the dialog and the page's collected problems."""
    if which == "share":
        answer_reviews(page, origin, share.SHARE_REVIEW, address=share.SHARE)
        problems = open_page(page, origin, share.SHARE, width=width, scheme=scheme)
        page.locator("#id_options-0-label").fill("Renamed option")
        save = page.get_by_role("button", name="Save", exact=True)
        available(save)
        save.click()
        name = "Save the share options?"
    elif which == "upload":
        problems = open_page(page, origin, artwork.PAGE, width=width, scheme=scheme)
        upload_banner(page)
        name = "Review campaign image"
    elif which == "remove":
        answer_reviews(page, origin, artwork.REMOVAL, address=artwork.PAGE)
        problems = open_page(page, origin, artwork.PAGE, width=width, scheme=scheme)
        page.get_by_role("button", name="Remove this image").click()
        name = "Remove this image?"
    else:
        answer_reviews(page, origin, workgroup.CONFIRM, address=workgroup.EDITOR)
        problems = open_page(page, origin, workgroup.EDITOR, width=width, scheme=scheme)
        page.get_by_label("ParishSoft Family WorkGroup").fill(workgroup.NAME)
        save = page.get_by_role("button", name="Save")
        available(save)
        save.click()
        name = "Save the No-reminders WorkGroup?"
    dialog = page.get_by_role("dialog", name=name)
    visible(dialog)
    return dialog, problems


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("which", ["share", "upload", "remove", "workgroup"])
def test_each_review_dialog_fits_with_its_buttons_in_view(
    page, component_origin, axe_source, which, width, scheme
):
    """Each page's review opens in the review dialog inside the window, at
    the review width on a laptop, as the classic review dialog did; its
    title, Apply and Cancel are in view and axe finds nothing (UX
    conventions, "Review dialog")."""
    dialog, problems = open_review(page, component_origin, which, width, scheme)
    found = dialog.evaluate(DIALOG)
    assert found["left"] >= 0 and found["right"] <= width
    assert found["title"] and found["apply"] and found["cancel"]
    if width == 1366:
        # The review dialog's 44rem, not the confirmation dialog's 34rem.
        assert round(found["width"]) == 704
    assert axe_violations(page, axe_source) == []
    assert problems == []


# An image's background, and the scheme's text colour (the plate's).
PLATE = """(image) => {
  const probe = document.createElement('div');
  probe.style.backgroundColor = 'var(--text)';
  image.parentElement.append(probe);
  const text = getComputedStyle(probe).backgroundColor;
  probe.remove();
  return {plate: getComputedStyle(image).backgroundColor, text};
}"""
TRANSPARENT = "rgba(0, 0, 0, 0)"


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_campaign_image_sits_on_a_light_plate_in_dark(page, component_origin, scheme):
    """A slot's current image and the review's image were drawn for the
    light Family pages and emails: a page icon is drawn in a Light and a
    Dark panel (#3001), the Dark one's image on the light plate behind its
    transparent parts and the Light one's on none, and the email banner in
    one light panel on none, whatever the page's scheme (UX conventions,
    "Image previews")."""
    dialog, _problems = open_review(page, component_origin, "upload", 1366, scheme)
    # The Welcome icon, the page's one current image.
    slot = (
        page.locator(".artwork-slot")
        .filter(has=page.locator("img.branding-preview"))
        .first
    )
    for panel in ("light", "dark"):
        image = slot.locator(f'[data-scheme="{panel}"] img.branding-preview')
        found = image.evaluate(PLATE)
        if panel == "dark":
            assert found["plate"] == found["text"] != TRANSPARENT
        else:
            assert found["plate"] == TRANSPARENT
    # The staged banner, in its one light panel.
    assert dialog.locator('[data-scheme="dark"]').count() == 0
    found = dialog.locator('[data-scheme="light"] img.branding-preview').evaluate(PLATE)
    assert found["plate"] == TRANSPARENT


# The Welcome page icon's and the banner's current images (artwork_components'
# assets 1 and 2), each served at a size its frame's shape does not match.
WELCOME_IMAGE = "/branding/00000000-0000-0000-0000-000000000001.png"
BANNER_IMAGE = "/branding/00000000-0000-0000-0000-000000000002.png"

# Each current image's box and its frame's, once every image has loaded.
FRAMES = """() => [...document.querySelectorAll('.artwork-box > img')].map((img) => {
  const box = img.parentElement.getBoundingClientRect();
  const r = img.getBoundingClientRect();
  return {
    loaded: img.complete && img.naturalWidth > 0,
    natural: [img.naturalWidth, img.naturalHeight],
    inside: r.left >= box.left - 0.5 && r.right <= box.right + 0.5
      && r.top >= box.top - 0.5 && r.bottom <= box.bottom + 0.5,
  };
})"""

# Whether a pointer at the start and at the middle of ``el``'s first line of
# words (or of its box, for a field) reaches ``el``: an image spilling out
# of its frame by a few pixels covers the caption's start, not its middle.
REACHED = """(el) => {
  const range = document.createRange();
  range.selectNodeContents(el);
  const line = range.getClientRects()[0];
  const r = line && line.width > 0 ? line : el.getBoundingClientRect();
  const y = r.top + r.height / 2;
  return [r.left + 2, r.left + r.width / 2].every((x) => {
    const hit = document.elementFromPoint(x, y);
    return el === hit || el.contains(hit);
  });
}"""


@pytest.mark.parametrize("width", [320, 1366])
def test_a_current_image_stays_inside_its_frame(page, component_origin, width):
    """A current image whose shape is not its slot's (a 1024 x 400 banner
    in the banner's 1024 x 217 frame, a 96 x 120 icon in the icon's square
    one) is scaled to fit inside its frame, so it covers neither the
    caption, nor Remove this image (which it would take clicks from), nor
    the file field (Image previews, UX conventions)."""

    def serve(body):
        """A route handler answering with ``body`` as a PNG."""
        return lambda route: route.fulfill(
            status=200, content_type="image/png", body=body
        )

    # A later route takes precedence over the autouse fixture's.
    page.route(f"**{BANNER_IMAGE}", serve(transparent_png(1024, 400)))
    page.route(f"**{WELCOME_IMAGE}", serve(transparent_png(96, 120)))
    problems = open_page(page, component_origin, artwork.SETTLED, width=width)
    eventually(
        page,
        "() => [...document.querySelectorAll('.artwork-box > img')]"
        ".every((img) => img.complete && img.naturalWidth > 0)",
    )
    # The banner once, in its one light panel, and the Welcome icon twice,
    # in its Light and Dark panels (#3001).
    banner = {"loaded": True, "natural": [1024, 400], "inside": True}
    welcome = {"loaded": True, "natural": [96, 120], "inside": True}
    assert page.evaluate(FRAMES) == [banner, welcome, welcome]
    for name in ("Welcome page icon", "Banner (top of the Family emails only)"):
        slot = page.locator(".artwork-slot").filter(
            has=page.get_by_role("heading", name=name, exact=True)
        )
        for part in (
            slot.locator("figcaption"),
            slot.get_by_role("button", name="Remove this image"),
            slot.get_by_label("Image"),
        ):
            part.scroll_into_view_if_needed()
            assert part.evaluate(REACHED), (name, part)
    assert problems == []


# The "Now" panel's body's spacing: from the header to its first part and
# from its last part to the panel's inner bottom edge.
NOW = """() => {
  const panel = document.getElementById('workgroup-status');
  const header = panel.querySelector(':scope > .panel-header').getBoundingClientRect();
  const body = panel.querySelector(':scope > .panel-body');
  const first = body.firstElementChild.getBoundingClientRect();
  const last = body.lastElementChild.getBoundingClientRect();
  const bottom = panel.getBoundingClientRect().bottom
    - parseFloat(getComputedStyle(panel).borderBottomWidth);
  return {top: first.top - header.bottom, bottom: bottom - last.bottom};
}"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "path",
    [
        "/reminder-workgroup-found",
        "/reminder-workgroup-missing",
        "/reminder-workgroup-off",
        workgroup.SETTLED,
        workgroup.REFUSED,
    ],
)
def test_the_now_panel_body_is_spaced_evenly(page, component_origin, path, width):
    """The WorkGroup's "Now", both a family panel and an in-place region,
    keeps the panel's own padding above its words as below them, with no
    part gap added under the header."""
    open_page(page, component_origin, path, width=width)
    found = page.evaluate(NOW)
    assert found["top"] > 0
    assert abs(found["top"] - found["bottom"]) < 1, found
