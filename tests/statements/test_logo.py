"""Tests for lifting the logo off its white paper
(parishkit.statements.logo), on the real logo and on a drawn one."""

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from parishkit.statements import logo

ROOT = Path(__file__).resolve().parents[2]
NAVY = (31, 58, 96)
GREY = (236, 236, 236)


def drawn():
    """Paper with a navy ring, white inside it, and a navy dot in that."""
    image = Image.new("RGB", (100, 80), (logo.PAPER,) * 3)
    draw = ImageDraw.Draw(image)
    draw.ellipse((20, 10, 80, 70), outline=NAVY, width=6)
    draw.ellipse((45, 35, 55, 45), fill=NAVY)
    return image


def test_the_outer_paper_is_transparent_and_cropped_away():
    result = logo.transparent(drawn())
    assert result.mode == "RGBA"
    # The ring's box, give or take its antialiasing.
    assert result.size[0] == pytest.approx(61, abs=2)
    assert result.size[1] == pytest.approx(61, abs=2)
    assert result.getpixel((0, 0))[3] == 0


def test_the_white_inside_the_artwork_is_kept():
    result = logo.transparent(drawn())
    middle = result.size[0] // 2
    # Between the ring and the dot: paper inside the artwork, still opaque.
    assert result.getpixel((middle - 15, middle)) == (logo.PAPER,) * 3 + (255,)
    assert result.getpixel((middle, middle))[:3] == NAVY


def test_the_artwork_looks_the_same_over_its_own_paper():
    """The unmixed edge, composited back over the paper, is the original."""
    original = drawn()
    result = logo.transparent(original)
    box = original.convert("L").point(lambda v: 255 if v < logo.PAPER - 3 else 0)
    left, top = box.getbbox()[:2]
    paper = Image.new("RGB", result.size, (logo.PAPER,) * 3)
    paper.paste(result, mask=result)
    crop = original.crop((left, top, left + result.width, top + result.height))
    worst = max(
        abs(a - b)
        for x in range(result.width)
        for y in range(result.height)
        for a, b in zip(paper.getpixel((x, y)), crop.getpixel((x, y)), strict=True)
    )
    assert worst <= 3


def test_the_real_logo_has_no_white_block():
    """Over the window's grey, the corners are the grey, not the paper."""
    with Image.open(ROOT / "parishkit-logo.png") as file:
        result = logo.transparent(file)
        assert result.width < file.width and result.height < file.height
    grey = Image.new("RGB", result.size, GREY)
    grey.paste(result, mask=result)
    for corner in ((0, 0), (result.width - 1, 0), (0, result.height - 1)):
        assert grey.getpixel(corner) == GREY


def test_the_emblem_is_the_house_without_the_lettering():
    """EMBLEM's box holds the house and no part of "ParishKit" below it:
    its bottom rows are paper."""
    with Image.open(ROOT / "parishkit-logo.png") as file:
        emblem = file.convert("RGB").crop(logo.EMBLEM)
    bottom = emblem.crop((0, emblem.height - 8, emblem.width, emblem.height))
    assert min(bottom.convert("L").getdata()) >= logo.PAPER - logo.PAPER_NOISE
    art = logo.transparent(emblem)
    assert art.width > 0.8 * emblem.width
