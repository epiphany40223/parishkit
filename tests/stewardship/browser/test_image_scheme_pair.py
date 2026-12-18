"""Admin previews show an image in light and dark where Families do (#3001).

UX conventions, "Image previews": an image Families see on a Family page
(the menu logo, the page icons, hosted images) is drawn in a Light and a
Dark panel side by side ({% themepair %}), stacked on a phone, each
labelled for the eye and each image's alt text naming its panel. Any other
image (the email banner, the favicon, the icon and large logo) is drawn once,
in one light panel with no label. A panel takes its own scheme's family
tokens whatever the page's scheme: the token Families see the image on, and
in the Dark panel the light plate they put behind an image. Each case opens
a preview at its real template, on a phone and a desktop width, with the
page itself in light and in dark: the current images of Campaign images,
Parish logos, setup's logo step and Hosted files, the two reviews' images,
and the chosen-image boxes. An empty Campaign images slot draws one empty
box of its preview's size; a page icon is drawn as wide as the Family
pages draw it; neither an image arriving nor a file being chosen moves
anything; and a browser without light-dark() shows the Light panel alone.
"""

import io

import pytest

from parishkit.stewardship.web.design_tokens import hex6

from ..test_stewardship_accent import COLORS as FAMILY_COLORS
from . import artwork_components as artwork
from . import branding_components as logos
from .test_admin_notices import open_page
from .test_artwork_dialog import upload_banner
from .test_branding_dialog import answer_uploads, dialog_of
from .test_components import axe_violations
from .test_family_ministry import begin
from .test_family_pages import paged_form
from .waits import eventually, hidden, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The addresses the fixture pages draw uploaded images from: Campaign images
# and the current logos, a review's staged images, setup's saved logo and a
# hosted file.
IMAGE_PATHS = ("/branding/", "/logos/assets/", "/setup/branding/assets/", "/files/")


def is_image(url):
    """Whether ``url`` is one of the fixture pages' uploaded images."""
    return any(part in url for part in IMAGE_PATHS)


def logo_png(width=64, height=32):
    """A dark mark on a transparent background, as a parish logo often is."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse((4, 4, width - 4, height - 4), fill=(17, 24, 39, 255))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def serve_images(page, body=None):
    """Answer every uploaded image the page asks for with ``body``
    (``logo_png`` by default)."""
    body = body or logo_png()
    page.route(
        is_image,
        lambda route: route.fulfill(status=200, content_type="image/png", body=body),
    )


def chosen(name="logo.png"):
    """A file for a file field: ``logo_png`` with its name and type."""
    return {"name": name, "mimeType": "image/png", "buffer": logo_png()}


def rgb(color):
    """A token's hex value as the rgb() string getComputedStyle reports."""
    digits = hex6(color).lstrip("#")
    return "rgb({}, {}, {})".format(*(int(digits[i : i + 2], 16) for i in (0, 2, 4)))


TRANSPARENT = "rgba(0, 0, 0, 0)"
# The token each pair's panels draw (data-on), by its family colour name.
TOKENS = {"surface": "surface", "page": "surface-subtle"}
PAIR, SINGLE = "pair", "single"

# Each visible pair in ``scope`` (a selector, or the document): whether it
# is a single panel, the token it is on, and each of its panels: its scheme,
# label, colours, its image's plate and alt text, and its box.
PAIRS = """(scope) => {
  const root = scope ? document.querySelector(scope) : document;
  return [...root.querySelectorAll('.theme-pair')]
    .filter((pair) => pair.checkVisibility())
    .map((pair) => ({
      single: pair.hasAttribute('data-single'),
      on: pair.dataset.on,
      panels: [...pair.children].map((panel) => {
        const style = getComputedStyle(panel);
        const label = panel.querySelector(':scope > .theme-panel-label');
        const image = panel.querySelector('img');
        const box = panel.getBoundingClientRect();
        return {
          scheme: panel.dataset.scheme,
          label: label ? label.textContent : null,
          labelShown: Boolean(label && label.checkVisibility()),
          labelHidden: label ? label.getAttribute('aria-hidden') : null,
          background: style.backgroundColor,
          color: style.color,
          plate: image ? getComputedStyle(image).backgroundColor : null,
          alt: image ? image.alt : null,
          box: [box.left, box.top, box.width, box.height],
        };
      }),
    }));
}"""


def check_pairs(page, width, scope=None):
    """Every visible pair in ``scope``, in page order, as PAIR or SINGLE.

    A pair is a Light then a Dark panel, each labelled for the eye only,
    one size, side by side on a desktop and stacked on a phone, each in its
    own scheme's colours on the token it names, its image on the Dark
    panel's plate and its alt text naming its panel (or empty, for a
    decorative thumbnail). A single is one light panel with no label, on
    the surface, its image on no plate and its alt text plain."""
    found = page.evaluate(PAIRS, scope)
    assert found
    kinds = []
    for pair in found:
        panels = pair["panels"]
        if pair["single"]:
            kinds.append(SINGLE)
            assert pair["on"] == "surface" and len(panels) == 1, pair
            (panel,) = panels
            assert panel["scheme"] == "light" and panel["label"] is None, pair
            colors = FAMILY_COLORS["light"]
            assert panel["background"] == rgb(colors["surface"]), pair
            assert panel["plate"] in (TRANSPARENT, None), pair
            assert not (panel["alt"] or "").endswith(("(Light)", "(Dark)")), pair
            left, _top, w, _h = panel["box"]
            assert left >= 0 and left + w <= width + 0.5, pair
            continue
        kinds.append(PAIR)
        light, dark = panels
        assert (light["scheme"], dark["scheme"]) == ("light", "dark")
        assert (light["label"], dark["label"]) == ("Light", "Dark")
        assert light["labelShown"] and dark["labelShown"]
        assert light["labelHidden"] == dark["labelHidden"] == "true"
        for panel in (light, dark):
            colors = FAMILY_COLORS[panel["scheme"]]
            assert panel["background"] == rgb(colors[TOKENS[pair["on"]]]), pair
            assert panel["color"] == rgb(colors["text"]), panel
        # The plate the Family pages put behind an image in dark, none in light.
        if light["alt"] is not None:
            assert light["plate"] == TRANSPARENT
            assert dark["plate"] == rgb(FAMILY_COLORS["dark"]["text"])
            if light["alt"] or dark["alt"]:
                assert light["alt"].endswith(" (Light)")
                assert dark["alt"].endswith(" (Dark)")
                assert light["alt"][:-8] == dark["alt"][:-7] != ""
        (left, top, w, h), (dleft, dtop, dw, dh) = light["box"], dark["box"]
        assert same_place([w, h], [dw, dh]), (light, dark)
        if width < 640:
            assert dtop >= top + h - 0.5 and same_place(dleft, left), (light, dark)
        else:
            assert dleft >= left + w - 0.5 and same_place(dtop, top), (light, dark)
        assert left >= 0 and dleft + dw <= width + 0.5
    return kinds


# Every page that shows an uploaded image's current preview: its fixture
# path, the scope its pairs are in, and which of its images have both
# panels, in page order. Campaign images: the email banner alone, the
# Welcome icon paired (the other slots are empty). Parish logos: only the
# menu logo, of the favicon, icon, menu logo and large logo.
CURRENT = {
    "campaign-images": (artwork.SETTLED, "#artwork-slots", [SINGLE, PAIR]),
    "parish-logos": (
        logos.SETTLED,
        "#branding-current",
        [SINGLE, SINGLE, PAIR, SINGLE],
    ),
    "setup-logo": ("/setup-branding-saved", "#logo-choice-preview", [PAIR]),
    "hosted-files": ("/hosted-files", "#hosted-file-table", None),
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("case", CURRENT)
def test_a_current_image_shows_in_both_schemes(
    page, component_origin, axe_source, case, width, scheme
):
    """Each current image Families see on a Family page is drawn in a Light
    and a Dark panel, any other once, whatever the page's own scheme, with
    no accessibility violation."""
    path, scope, expected = CURRENT[case]
    serve_images(page)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    eventually(page, "() => [...document.images].every((img) => img.complete)")
    kinds = check_pairs(page, width, scope)
    # Every hosted image is paired.
    assert kinds == (expected or [PAIR] * len(kinds))
    # A pair holds an image in every panel: an empty slot draws none.
    assert page.locator(f"{scope} .theme-panel:not(:has(img))").count() == 0
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each Campaign images slot's frame: its slot, its box, and its empty box's
# box and text, if it is empty, or its pair's box.
SLOT_FRAMES = """() => [...document.querySelectorAll('.artwork-slot')].map((slot) => {
  const frame = slot.querySelector('.artwork-frame');
  const empty = frame.querySelector('.artwork-empty');
  const pair = frame.querySelector('.theme-pair');
  const box = (node) => {
    const r = node.getBoundingClientRect();
    return [r.width, r.height];
  };
  return {
    slot: slot.getAttribute('aria-labelledby').replace('artwork-slot-', ''),
    frame: box(frame),
    inner: box(empty || pair),
    text: empty ? empty.textContent : null,
    panels: frame.querySelectorAll('.theme-panel').length,
  };
})"""


@pytest.mark.parametrize("width", [320, 1366])
def test_an_empty_campaign_image_slot_keeps_its_previews_room(
    page, component_origin, width
):
    """An empty slot draws one empty box holding "No image is set.", with no
    panels, as wide as the panels its image would have and as tall as they
    and their caption, so a slot gaining or losing its image moves nothing
    (#736): a page icon's slot that of the Welcome icon's pair, the banner's
    that of its own single panel once it is set."""
    serve_images(page)
    open_page(page, component_origin, artwork.PAGE, width=width)
    empty = {frame["slot"]: frame for frame in page.evaluate(SLOT_FRAMES)}
    for slot in ("banner", "member", "financial", "closing"):
        assert empty[slot]["text"] == "No image is set.", empty[slot]
        assert empty[slot]["panels"] == 0, empty[slot]
    welcome = empty["welcome"]
    assert welcome["text"] is None and welcome["panels"] == 2
    for slot in ("member", "financial", "closing"):
        assert same_place(empty[slot]["frame"], welcome["frame"]), (slot, empty)
        assert same_place(empty[slot]["inner"][0], welcome["inner"][0]), (slot, empty)
    page.goto(component_origin + artwork.SETTLED)
    visible(page.locator("main h1"))
    settled = {frame["slot"]: frame for frame in page.evaluate(SLOT_FRAMES)}
    assert settled["banner"]["panels"] == 1
    assert same_place(settled["banner"]["frame"], empty["banner"]["frame"])
    assert same_place(settled["banner"]["inner"][0], empty["banner"]["inner"][0])


@pytest.mark.parametrize("width", [320, 1366])
def test_a_small_page_icon_previews_as_wide_as_families_see_it(
    page, component_origin, width
):
    """A 64-pixel page icon is drawn 6rem wide on the Family pages
    (.family-page-icon), so its preview in each panel is that wide too, and
    the Dark panel's plate covers the image alone, not a bigger box."""
    # The Family form's /branding/welcome.png is one of IMAGE_PATHS too.
    serve_images(page, logo_png(64, 64))
    open_page(page, component_origin, artwork.SMALL_ICON, width=width)
    images = page.locator("#artwork-slots .theme-panel img")
    eventually(page, "() => [...document.images].every((img) => img.complete)")
    drawn = images.evaluate_all(
        "(all) => all.map((img) => [img.getBoundingClientRect().width,"
        " img.getBoundingClientRect().height, img.naturalWidth])"
    )
    assert len(drawn) == 2
    form = paged_form()
    form["images"] = {
        "welcome": {"url": "/branding/welcome.png", "width": 64, "height": 64}
    }
    begin(page, component_origin, form, None)
    icon = page.locator('[data-page="intro"] img.family-page-icon')
    visible(icon)
    family = icon.evaluate(
        "(img) => [img.getBoundingClientRect().width,"
        " img.getBoundingClientRect().height]"
    )
    assert family[0] > 64
    for width_drawn, height_drawn, natural in drawn:
        assert natural == 64
        assert same_place([width_drawn, height_drawn], family)


# The pairs' and their panels' boxes, every empty box, and the top of every
# file field, caption and table row after them.
PLACES = """() => [
  ...document.querySelectorAll('.theme-pair, .theme-panel, .artwork-empty, '
    + 'input[type=file], figcaption, tbody tr'),
].filter((node) => node.checkVisibility()).map((node) => {
  const box = node.getBoundingClientRect();
  return [box.left, box.top, box.width, box.height];
})"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("case", CURRENT)
def test_an_image_arriving_moves_nothing(page, component_origin, case, width):
    """Each panel keeps the room of its image before the file arrives, so
    the images loading moves no panel, caption, field or row (#736)."""
    path, _scope, _expected = CURRENT[case]
    body = logo_png()
    held, released = [], []

    def hold(route):
        """Keep each image back until the page is measured, then serve it."""
        if released:
            route.fulfill(status=200, content_type="image/png", body=body)
        else:
            held.append(route)

    page.route(is_image, hold)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path, wait_until="domcontentloaded")
    visible(page.locator("main h1"))
    eventually(page, "() => document.querySelector('.theme-pair img[src]') !== null")
    before = page.evaluate(PLACES)
    assert held and before
    released.append(True)
    for route in held:
        route.fulfill(status=200, content_type="image/png", body=body)
    # Every image with a source (a chosen-image box has none yet) has arrived.
    eventually(
        page,
        "() => [...document.querySelectorAll('.theme-pair img[src]')]"
        ".every((img) => img.complete && img.naturalWidth > 0)",
    )
    assert same_place(page.evaluate(PLACES), before)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("which", ["campaign-images", "parish-logos"])
def test_a_reviewed_image_shows_in_both_schemes(
    page, component_origin, axe_source, which, width, scheme
):
    """The review dialog draws each image it reviews as the page draws the
    current one: the staged email banner in one light panel, of the
    generated logo sizes only the menu logo in a Light and a Dark panel."""
    serve_images(page)
    if which == "campaign-images":
        problems = open_page(
            page, component_origin, artwork.PAGE, width=width, scheme=scheme
        )
        upload_banner(page)
        dialog = page.get_by_role("dialog", name="Review campaign image")
        visible(dialog)
        expected = [SINGLE]
    else:
        answer_uploads(page, component_origin)
        problems = open_page(
            page, component_origin, logos.PAGE, width=width, scheme=scheme
        )
        page.locator("#id_logo").set_input_files(chosen())
        page.get_by_role("button", name="Upload and review logos").click()
        dialog = dialog_of(page)
        expected = [SINGLE, SINGLE, PAIR, SINGLE]
    eventually(page, "() => [...document.images].every((img) => img.complete)")
    # The review lists the sizes in its own order: the paired one is the
    # menu logo (named by its label, "menu", in this fixture).
    assert sorted(check_pairs(page, width, "dialog[open]")) == sorted(expected)
    paired = dialog.locator(".theme-pair:not([data-single]) img")
    alts = paired.evaluate_all("(all) => all.map((img) => img.alt)")
    assert all(alt.lower().startswith("menu") for alt in alts)
    assert len(alts) == 2 * expected.count(PAIR)
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each file field's chosen-image box: its fixture path, the field, and
# whether the chosen image gets both panels (Basic's and the setup step's
# image becomes the menu logo; the favicon is no Family page's).
CHOSEN = {
    "setup-logo": ("/setup-branding", "#id_logo", PAIR),
    "parish-logos-basic": (logos.PAGE, "#id_logo", PAIR),
    "parish-logos-menu": (logos.ADVANCED_PAGE, "#id_menu", PAIR),
    "parish-logos-favicon": (logos.ADVANCED_PAGE, "#id_favicon", SINGLE),
}


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("case", CHOSEN)
def test_a_chosen_image_shows_in_both_schemes_in_place(
    page, component_origin, case, width
):
    """Choosing a file draws it in the box's panels at once (both, or one
    for a size no Family page draws), each image's alt text naming its
    panel, and a file that is no image brings the empty text back; neither
    moves the box or its field."""
    path, field_id, expected = CHOSEN[case]
    serve_images(page)
    problems = open_page(page, component_origin, path, width=width)
    field = page.locator(field_id)
    box = page.locator("#" + field.get_attribute("data-preview-target"))
    pair, empty = box.locator(".theme-pair"), box.locator(".file-preview-empty")
    visible(empty)
    hidden(pair)
    where = """(node) => [node, document.getElementById(node.dataset.previewTarget)]
      .map((part) => { const r = part.getBoundingClientRect();
        return [r.left, r.top, r.width, r.height]; })"""
    places = field.evaluate(where)
    field.set_input_files(chosen())
    visible(pair)
    hidden(empty)
    eventually(
        page,
        "(box) => [...box.querySelectorAll('img')].every((img) => img.complete"
        " && img.naturalWidth > 0 && img.src.startsWith('blob:'))",
        arg=box.element_handle(),
    )
    assert check_pairs(page, width, "#" + box.get_attribute("id")) == [expected]
    sources = box.locator("img").evaluate_all("(all) => all.map((img) => img.src)")
    assert len(sources) == (2 if expected == PAIR else 1)
    assert len(set(sources)) == 1
    # One colon at most: "Menu logo: the image you chose (Light)".
    alts = box.locator("img").evaluate_all("(all) => all.map((img) => img.alt)")
    assert all(alt and alt.count(":") <= 1 for alt in alts), alts
    assert same_place(field.evaluate(where), places)
    field.set_input_files(
        {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"not an image"}
    )
    visible(empty)
    hidden(pair)
    assert same_place(field.evaluate(where), places)
    assert problems == []


# The rules a browser without light-dark() applies (UI-B-001): those inside
# each "@supports not (color: light-dark(…))" block of the page's own sheets
# that draw the pair, added on top of the page's sheets as if their test
# held. Adopted sheets are CSSOM, which the page's CSP allows.
WITHOUT_LIGHT_DARK = """() => {
  const rules = [];
  const walk = (list) => {
    for (const rule of list) {
      if (rule instanceof CSSSupportsRule) {
        if (/not\\s*\\(\\s*color\\s*:\\s*light-dark\\(/.test(rule.conditionText)) {
          rules.push(...[...rule.cssRules].map((inner) => inner.cssText)
            .filter((text) => text.includes('theme-')));
        }
      } else if (rule.cssRules) {
        walk(rule.cssRules);
      }
    }
  };
  for (const sheet of document.styleSheets) walk(sheet.cssRules);
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(rules.join('\\n'));
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  return rules.length;
}"""

# Each visible pair's own width and its panels' schemes, visibility and
# widths.
SHOWN = """() => [...document.querySelectorAll('.theme-pair')]
  .filter((pair) => pair.checkVisibility())
  .map((pair) => ({
    width: pair.getBoundingClientRect().width,
    panels: [...pair.children].map((panel) => [panel.dataset.scheme,
      panel.checkVisibility(), panel.getBoundingClientRect().width]),
  }))"""


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "path",
    # The classic sample is setup's Parish logos step since Parish logos
    # converted (#3072).
    [artwork.SETTLED, "/setup-branding-saved", "/hosted-files"],
    ids=["converted", "classic", "table"],
)
def test_without_light_dark_only_the_light_panel_shows(
    page, component_origin, path, width
):
    """A browser without light-dark() has only the light tokens, so it
    cannot draw the Dark panel: each pair shows its Light panel alone, the
    pair as narrow as that panel, on a classic and a converted page."""
    serve_images(page)
    problems = open_page(page, component_origin, path, width=width, scheme="dark")
    before = page.evaluate(SHOWN)
    assert any(len(pair["panels"]) == 2 for pair in before)
    assert page.evaluate(WITHOUT_LIGHT_DARK) >= 2
    after = page.evaluate(SHOWN)
    assert len(after) == len(before)
    for pair in after:
        shown = [panel for panel in pair["panels"] if panel[1]]
        assert [scheme for scheme, *_ in shown] == ["light"], pair
        assert {scheme for scheme, *_ in pair["panels"]} <= {"light", "dark"}
        if path != "/hosted-files":
            assert same_place(shown[0][2], pair["width"]), pair
    assert problems == []
