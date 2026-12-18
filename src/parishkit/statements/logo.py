"""The ParishKit logo, with its paper made transparent, for the window.

The logo file (parishkit-logo.png at the repository's top, shared with the
other products) has an emblem, the house, above the "ParishKit" lettering;
the app shows the emblem alone (EMBLEM), beside its own name. It is drawn
on near-white paper, which on the window's grey
shows as a white block. transparent() lifts the artwork off it: the paper
around the artwork becomes transparent, its antialiased edge is unmixed
from the paper colour so that it blends into any background without a
light fringe, and the white inside the artwork (the glyphs on the tiles) is
kept. The result is cropped to the artwork.
"""

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageMath

# The part of the logo file with the house, without the "ParishKit"
# lettering, as (left, top, right, bottom): the window's logo and the icon.
EMBLEM = (230, 0, 800, 450)

# The paper's colour in each channel (the file's is 254, not 255), and how
# far below it a pixel still counts as paper rather than artwork.
PAPER = 254
PAPER_NOISE = 3
# How far into the artwork, in pixels, the antialiased edge reaches.
EDGE = 3
# The least opacity that counts as artwork when cropping.
VISIBLE = 16


def transparent(image):
    """The logo as RGBA: its outer paper transparent, cropped to the art."""
    rgb = image.convert("RGB")
    lightness = darkest_channel(rgb)
    unmixed = unmix(rgb, paper_opacity(lightness))
    result = rgb.convert("RGBA")
    edge = outer_paper(lightness).filter(ImageFilter.MaxFilter(2 * EDGE + 1))
    result.paste(unmixed, mask=edge)
    visible = result.getchannel("A").point(lambda v: 255 if v > VISIBLE else 0)
    return result.crop(visible.getbbox())


def darkest_channel(rgb):
    """Each pixel's darkest channel: how far it is from white at most."""
    r, g, b = rgb.split()
    return ImageChops.darker(ImageChops.darker(r, g), b)


def outer_paper(lightness):
    """A mask of the paper connected to the image's border (255), not the
    white inside the artwork."""
    paper = lightness.point(lambda v: 255 if v >= PAPER - 8 else 0)
    width, height = paper.size
    for corner in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if paper.getpixel(corner) == 255:
            ImageDraw.floodfill(paper, corner, 128)
    return paper.point(lambda v: 255 if v == 128 else 0)


def paper_opacity(lightness):
    """The least opacity that, over the paper, gives each pixel's darkest
    channel: 0 for the paper itself, 255 for full colour."""
    return lightness.point(
        lambda v: 0 if v >= PAPER - PAPER_NOISE else round((PAPER - v) * 255 / PAPER)
    )


def unmix(rgb, alpha):
    """rgb's colours with the paper taken out at the given opacity, as
    RGBA: over the paper, they look exactly as before."""
    channels = [unmix_channel(channel, alpha) for channel in rgb.split()]
    return Image.merge("RGBA", (*channels, alpha))


def unmix_channel(channel, alpha):
    """One channel's colour C, from c = a*C + (1 - a)*PAPER."""
    return ImageMath.lambda_eval(
        lambda e: e["convert"](
            e["max"](
                e["min"](
                    (e["c"] * 1.0 - PAPER * (1 - e["a"] / 255.0))
                    * 255.0
                    / e["max"](e["a"] * 1.0, 1.0),
                    255,
                ),
                0,
            ),
            "L",
        ),
        c=channel,
        a=alpha,
    )
