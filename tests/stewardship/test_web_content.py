"""Hostile content, bounded image decode and spreadsheet/header injection cases."""

from io import BytesIO

import pytest
from PIL import Image

from parishkit.stewardship.web.content import (
    ADMIN_DIGEST_PLACEHOLDERS,
    FAMILY_NAME_PLACEHOLDERS,
    LOGO_SIZES,
    MAX_IMAGE_BYTES,
    MAX_SUBJECT,
    MAX_TEXT_BYTES,
    PLACEHOLDERS,
    prepare_content,
    prepare_graphics,
    render_template,
    sanitize_html,
    subject_line,
    validate_template,
)
from parishkit.stewardship.web.exports import csv_cell, download_headers

from .hosted_file_samples import BROKEN_PICTURES


def test_name_placeholders_are_family_values_never_digest_values():
    """Both name placeholders and the older name validate; no digest carries one."""
    names = {
        "family_name",
        "head_salutation",
        "family_member_names",
        "all_family_member_names",
    }
    assert names == FAMILY_NAME_PLACEHOLDERS
    assert names <= PLACEHOLDERS
    assert not names & ADMIN_DIGEST_PLACEHOLDERS
    template = "".join("{{ " + name + " }}" for name in sorted(names))
    assert validate_template(template) == names
    rendered = render_template(
        "<p>Dear {{ head_salutation }} ({{ family_member_names }}); "
        "{{ all_family_member_names }}</p>",
        {
            "head_salutation": "Andrew and Betty Test",
            "family_member_names": "Andrew and Betty Test",
            "all_family_member_names": "Andrew, Betty and Cy Test",
        },
        html=True,
    )
    assert rendered == (
        "<p>Dear Andrew and Betty Test (Andrew and Betty Test); "
        "Andrew, Betty and Cy Test</p>"
    )


@pytest.mark.parametrize(
    "html",
    [
        "<script>secret()</script>",
        "<img src='https://tracking.example/a'>",
        "<svg onload='secret()'><script>secret()</script></svg>",
        "<form><input name='secret'></form>",
        "<!--secret--><iframe src='https://tracking.example'>secret</iframe>",
    ],
)
def test_active_or_tracking_content_is_removed(html):
    """Unsupported markup cannot retain execution, forms or remote resource loads."""
    result = sanitize_html(html)
    assert "secret" not in result and "tracking.example" not in result


def test_safe_markup_and_plain_text_roundtrip():
    """Sanitization is idempotent and plain text is generated independently."""
    result = prepare_content(
        '<h2>Hello</h2><p style="color:red" onclick="alert(1)">A &amp; B '
        '<a href="https://example.org" title="Visit">link</a></p>'
    )
    assert "style" not in result.html and "onclick" not in result.html
    assert "noopener noreferrer" in result.html
    assert result.text == "Hello\n\nA & B link: https://example.org"
    assert sanitize_html(result.html) == result.html
    assert (
        prepare_content("<p>A</p>", text="Edited alternative").text
        == "Edited alternative"
    )


# Chrome/WebKit editable regions: a bare first line, one <div> per line,
# <div><br></div> for a blank line, <b> for bold and styled spans.
CHROME_EDITOR = (
    "Dear {{ family_member_names }}:<div><br></div>"
    '<div>Stewardship is <b>a way</b> of <span style="color:red">life</span>.'
    "</div><div><br></div><div>In gratitude,<br>The Committee<br></div>"
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (
            CHROME_EDITOR,
            "<p>Dear {{ family_member_names }}:</p>"
            "<p>Stewardship is <strong>a way</strong> of life.</p>"
            "<p>In gratitude,<br>The Committee</p>",
        ),
        # Wrappers of blocks unwrap; a line wrapper inside a list item breaks.
        (
            "<section><div>One</div><div><ul><li><div>a</div><div>b</div></li>"
            "</ul></div></section>",
            "<p>One</p><ul><li>a<br>b</li></ul>",
        ),
        (
            "<blockquote><div>q1</div><div>q2</div></blockquote><i>x</i>",
            "<blockquote><p>q1</p><p>q2</p></blockquote><em>x</em>",
        ),
        ("<h1>Title</h1><h5>Sub</h5>", "<h2>Title</h2><h3>Sub</h3>"),
        ("<div>loose<p>block</p></div>", "<p>loose</p><p>block</p>"),
        # Text typed or pasted into the HTML source box keeps its paragraphs.
        (
            "Dear Alex,\r\n\r\nLine one\nLine two\n\n\n  Last",
            "<p>Dear Alex,</p><p>Line one<br>Line two</p><p>Last</p>",
        ),
        (
            '<div onclick="x()"><script>secret()</script>safe</div>',
            "<p>safe</p>",
        ),
    ],
)
def test_editor_and_plain_structure_survives_sanitizing(value, expected):
    """Browser line wrappers become paragraphs instead of one run-on paragraph."""
    assert sanitize_html(value) == expected
    assert sanitize_html(expected) == expected


TIMES = (
    "<table><thead><tr><th>Day</th><th>Mass</th></tr></thead><tbody>"
    "<tr><td>Saturday</td><td>5:00 pm</td></tr>"
    "<tr><td>Sunday</td><td>9:00 am</td></tr></tbody></table>"
)


@pytest.mark.parametrize(
    "value,expected,text",
    [
        (
            f"<p>Come.</p>{TIMES}<p>All are welcome.</p>",
            "<p>Come.</p><p>Day Mass<br>Saturday 5:00 pm<br>Sunday 9:00 am</p>"
            "<p>All are welcome.</p>",
            "Come.\n\nDay Mass\nSaturday 5:00 pm\nSunday 9:00 am\n\nAll are welcome.",
        ),
        # As written by hand: indented, with a caption, and words around it.
        (
            "Times:\n<table>\n  <caption>Mass</caption>\n  <tr>\n    <td> Sat </td>\n"
            "    <td>5 pm<br></td>\n  </tr>\n</table>\nCome early.",
            "<p>Times:\n</p><p>Mass<br>Sat 5 pm</p><p>\nCome early.</p>",
            "Times:\n\nMass\nSat 5 pm\n\nCome early.",
        ),
        # Empty cells and rows add nothing, however a program writes them.
        (
            "<table><tr><td></td><td>a</td><td>&nbsp;</td><td><p>&nbsp;</p></td>"
            "<td>b</td></tr><tr><td><br></td><td> </td></tr><tr></tr>"
            "<tr><td>c</td></tr></table>",
            "<p>a b<br>c</p>",
            "a b\nc",
        ),
        ("<p>a</p><table><tr><td></td></tr></table><p>b</p>", "<p>a</p><p>b</p>", None),
        # Cells that hold paragraphs, headings or lists keep them, as before.
        (
            "<table><tr><td>\n<p>Sat</p>\n</td><td><p>5 pm</p></td></tr>"
            "<tr><td><p>Sun</p></td><td>9 am</td></tr></table>",
            "<p>Sat</p><p>5 pm</p><p>Sun</p><p>9 am</p>",
            "Sat\n\n5 pm\n\nSun\n\n9 am",
        ),
        (
            "<table><tr><td><h2>News</h2><ul><li>a</li></ul></td></tr></table>",
            "<h2>News</h2><ul><li>a</li></ul>",
            "News\n\n- a",
        ),
        # A table in a cell is a paragraph of its own.
        (
            "<table><tr><td>Mass</td><td><table><tr><td>Sat</td><td>5 pm</td></tr>"
            "<tr><td>Sun</td><td>9 am</td></tr></table></td><td>Hall</td></tr>"
            "<tr><td>End</td></tr></table>",
            "<p>Mass</p><p>Sat 5 pm<br>Sun 9 am</p><p>Hall<br>End</p>",
            "Mass\n\nSat 5 pm\nSun 9 am\n\nHall\nEnd",
        ),
        # Broken: nothing closed, and words where a table can't have them.
        (
            "<table>Words<tr><td>Sat<td>5 pm<tr><td>Sun<td>9 am",
            "<p>Words</p><p>Sat 5 pm<br>Sun 9 am</p>",
            "Words\n\nSat 5 pm\nSun 9 am",
        ),
        # Inside a list item, a quotation, a heading and bold words.
        (
            "<ul><li>Times<table><tr><td>Sat</td><td><p>5 pm</p></td><td>Hall</td>"
            "</tr></table>Come</li><li><table><tr><td>a</td></tr></table></li></ul>",
            "<ul><li>Times<br>Sat<br>5 pm Hall<br>Come</li><li>a</li></ul>",
            "- Times\nSat\n5 pm Hall\nCome\n- a",
        ),
        # The author's own line break after the table is the only one.
        (
            "<ul><li><table><tr><td>a</td></tr></table>\n<br>b</li></ul>",
            "<ul><li>a\n<br>b</li></ul>",
            None,
        ),
        (
            "<blockquote><table><tr><td>a</td><td>b</td></tr></table></blockquote>",
            "<blockquote><p>a b</p></blockquote>",
            "a b",
        ),
        (
            "<h2><table><tr><td>a</td><td>b</td></tr><tr><td>c</td></tr></table></h2>",
            "<h2>a b<br>c</h2>",
            "a b\nc",
        ),
        (
            "<strong><table><tr><td>a</td><td>b</td></tr></table></strong>",
            "<strong>a b</strong>",
            "a b",
        ),
    ],
)
def test_a_tables_words_stay_apart(value, expected, text):
    """A cell ends in a space and a row in a line break, in the HTML and in the
    plain text made from it (#4304); the table itself is still removed."""
    assert sanitize_html(value) == expected
    assert sanitize_html(expected) == expected
    if text is not None:
        assert prepare_content(value).text == text


@pytest.mark.parametrize(
    "value",
    [
        # A table saved before #4304 has only its words left, run together.
        "<p>Come.</p>DayMassSaturday5:00 pm<p>All are welcome.</p>",
        "Hello {{ family_code }}",
        "One line of text",
        "<p>a</p>\n<p></p><p>b<br></p>",
        "<h2>TEST</h2><p>banner</p>Inline template {{ family_url }}",
    ],
)
def test_canonical_content_is_left_unchanged(value):
    """Canonical parts, and their concatenation, stay fixed points."""
    assert sanitize_html(value) == value


@pytest.mark.parametrize(
    "value,expected",
    [
        ("<span>Thanks\n\nPeace</span>", "<p>Thanks</p><p>Peace</p>"),
        ("Hello\n\nWorld <!-- note -->", "<p>Hello</p><p>World</p>"),
        ("Dear <family name>,\n\nThanks", "<p>Dear ,</p><p>Thanks</p>"),
        ("<script>x</script>a\nb", "<p>a<br>b</p>"),
        ("<span>a &amp; b\n\nc &lt; d</span>", "<p>a &amp; b</p><p>c &lt; d</p>"),
        ("<span>\n</span>", ""),
    ],
    ids=["span", "comment", "unknown-tag", "dropped-content", "entities", "blank"],
)
def test_sanitizing_is_idempotent_when_every_tag_is_stripped(value, expected):
    """Stripped markup that leaves line breaks still yields a fixed point (#301)."""
    assert sanitize_html(value) == expected
    assert sanitize_html(expected) == expected


@pytest.mark.parametrize(
    "image,expected",
    [
        ("/files/" + "A" * 43, None),
        ("/files/short", "<p>Thanks</p><p>Peace</p>"),
        ("https://elsewhere.example/x.png", "<p>Thanks</p><p>Peace</p>"),
    ],
    ids=["hosted-image-kept", "malformed-file-link", "foreign-image"],
)
def test_rendered_sanitizing_is_idempotent_with_an_origin(image, expected):
    """A render (with a hosted-file origin) is a fixed point too (#301).

    A kept hosted image is markup, so the text around it is left alone; a
    dropped image leaves only line-broken text, which becomes paragraphs.
    """
    origin = "https://stewardship.example.org"
    source = image if image.startswith("https:") else origin + image
    value = f'<img src="{source}" alt="x">Thanks\n\nPeace'
    once = sanitize_html(value, origin=origin)
    assert once == (expected or value)
    assert sanitize_html(once, origin=origin) == once


@pytest.mark.parametrize("opened", ["<table><tr><td>", "<div>"])
def test_tags_nested_beyond_reason_are_refused_as_unreadable(opened):
    """The editor's preview answers ``ValueError`` with a refusal; Python's own
    ``RecursionError`` would be a server error (#4304)."""
    assert sanitize_html(opened * 20 + "deep") == "<p>deep</p>"
    with pytest.raises(ValueError, match="too many tags"):
        sanitize_html(opened * 3000 + "deep")


def test_plain_text_keeps_paragraphs_lists_and_link_targets():
    """Blank lines between blocks, bullets and numbers, and "label: URL" links."""
    result = prepare_content(
        "<p>Dear Alex,</p><p>First<br>second</p>"
        '<ul><li>a<ul><li>nested</li></ul></li><li><a href="{{ family_url }}">'
        "Begin</a></li></ul><ol><li>one</li><li>two</li></ol>"
        '<p><a href="mailto:office@example.org">office@example.org</a> or '
        '<a href="https://example.org/">https://example.org/</a></p>'
    )
    assert result.text == (
        "Dear Alex,\n\nFirst\nsecond\n\n- a\n  - nested\n"
        "- Begin: {{ family_url }}\n\n1. one\n2. two\n\n"
        "office@example.org or https://example.org/"
    )


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,secret",
        "file:///private",
        "java&#x09;script:alert(1)",
    ],
)
def test_unsafe_link_schemes_are_not_preserved(url):
    """HTML entity/control tricks cannot create active link destinations."""
    assert "href" not in sanitize_html(f'<a href="{url}">link</a>')


@pytest.mark.parametrize(
    "value",
    [
        "{{unknown}}",
        "{{family.name}}",
        "{% include 'x' %}",
        "{# comment #}",
        "{{family_name",
        "secret\x00",
        "x" * (MAX_TEXT_BYTES + 1),
        "\ud800",
    ],
)
def test_invalid_templates_reject_without_echo(value):
    """The template language contains only approved simple placeholders."""
    with pytest.raises(ValueError) as error:
        validate_template(value)
    assert "secret" not in str(error.value)


def test_substitution_is_inert_and_output_is_sanitized_again():
    """Escaping handles text/attribute contexts; post-render URL filtering remains."""
    values = {
        "family_name": '<img src="https://tracking.example">',
        "family_url": "javascript:alert(1)",
    }
    result = render_template(
        '<p>{{ family_name }}</p><a href="{{family_url}}">Go</a>', values, html=True
    )
    assert "<img" not in result and "href" not in result
    with pytest.raises(ValueError):
        render_template("{{family_name}}", {})


CONTROLS = [chr(code) for code in (*range(1, 32), *range(127, 160))]


@pytest.mark.parametrize("char", [*CONTROLS, "\u2028", "\u2029", "\r\n"])
def test_no_control_or_line_break_of_a_name_reaches_a_subject(char):
    """A name can't inject a header, nor keep its Family from its email (#4180)."""
    rendered = render_template(
        "For {{family_name}}", {"family_name": f"a{char}Bcc:bad"}, subject=True
    )
    assert rendered == "For a Bcc:bad"
    assert len(rendered.splitlines()) == 1


def test_an_ordinary_subject_stays_as_it_is():
    """Nothing in use changes, down to its spaces, at the limit too."""
    for text in ("Our  parish\u00a0— {{x ", "a" * MAX_SUBJECT):
        assert subject_line(text) == text


@pytest.mark.parametrize(
    "whole",
    [
        "\U0001f600",
        "e\u0323\u0301",
        "\U0001f44d\U0001f3fd",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "\u2665\ufe0f",
        "\U0001f1fa\U0001f1f8",
        # Scotland's flag, written with tag characters.
        "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",
    ],
)
def test_a_long_subject_is_cut_between_characters(whole):
    """Wherever the limit falls, a character is there whole or not at all."""
    for before in range(8):
        name = "a" * (MAX_SUBJECT - before) + whole * 2 + "b" * 20
        cut = render_template("{{family_name}}", {"family_name": name}, subject=True)
        assert len(cut) <= MAX_SUBJECT and cut.endswith("…")
        kept = cut[:-1].lstrip("a")
        assert kept.replace(whole, "").strip("b") == ""
        assert name.startswith(cut[:-1])


def png(size=(300, 200)):
    """An entirely synthetic raster, never an image from parish data."""
    buffer = BytesIO()
    Image.new("RGB", size, "blue").save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


def test_graphic_variants_decode_reencode_and_use_random_names():
    """All output is static bounded PNG regardless of the caller's filename."""
    first, second = prepare_graphics(png()), prepare_graphics(png())
    assert set(first) == {"large", "menu", "icon", "favicon"}
    assert first["large"].name != second["large"].name
    for label, (widest, tallest) in LOGO_SIZES.items():
        result = first[label]
        with Image.open(BytesIO(result.data)) as image:
            assert image.format == "PNG" and not image.info
            assert image.size == (result.width, result.height)
            assert image.width <= widest and image.height <= tallest
        assert result.content_type == "image/png" and result.name.endswith(".png")


@pytest.mark.parametrize(
    "size, menu, icon",
    [
        # A square logo is the same 128-pixel square at menu and icon size.
        ((1000, 1000), (128, 128), (128, 128)),
        # A 4:1 wordmark keeps a 128-pixel-tall menu logo (#1062), while the
        # icon still fits a 128-pixel square.
        ((2048, 512), (512, 128), (128, 32)),
        # Wider than 4:1 is bound by the menu's 512-pixel width.
        ((1024, 128), (512, 64), (128, 16)),
        # A small upload is never enlarged.
        ((200, 50), (200, 50), (128, 32)),
    ],
)
def test_one_image_menu_logo_may_be_wide(size, menu, icon):
    """One image makes a menu logo within 512 x 128 and an icon within 128."""
    graphics = prepare_graphics(png(size))
    assert (graphics["menu"].width, graphics["menu"].height) == menu
    assert (graphics["icon"].width, graphics["icon"].height) == icon


@pytest.mark.parametrize(
    "data",
    [
        b"<svg onload='secret()'/>",
        b"not an image",
        b"x" * (MAX_IMAGE_BYTES + 1),
        b"GIF89a",
        *BROKEN_PICTURES.values(),
    ],
)
def test_invalid_graphics_fail_without_reflecting_bytes(data):
    """Signature, type, decode and compressed-size boundaries fail closed."""
    with pytest.raises(ValueError, match="supported, bounded static image"):
        prepare_graphics(BytesIO(data))


def test_pixel_limit_precedes_full_decode(monkeypatch):
    """An image's metadata cannot silently relax the app's decompression budget."""
    monkeypatch.setattr("parishkit.stewardship.web.content.MAX_IMAGE_PIXELS", 10)
    with pytest.raises(ValueError):
        prepare_graphics(png((4, 4)))


@pytest.mark.parametrize(
    "value",
    [
        "=1+1",
        "+cmd",
        "-cmd",
        "@sum(1)",
        " \t=1",
        "\ttext",
        "\rtext",
        "\u00a0=1",
        "\ufeff=1",
    ],
)
def test_csv_formula_neutralization(value):
    """Spreadsheet import cannot execute formulas hidden behind friendly spacing."""
    assert csv_cell(value) == "'" + value
    assert csv_cell("plain, text") == "plain, text"
    assert csv_cell(None) == ""


@pytest.mark.parametrize(
    "filename",
    [
        "../private.csv",
        "a\\b.csv",
        "a\r\nHeader: value",
        "\ud800.csv",
        "\u202esecret.csv",
        "",
        ".",
        "..",
    ],
)
def test_download_filename_rejects_paths_controls_and_surrogates(filename):
    """No header/path injection or bidirectional filename spoofing is retained."""
    with pytest.raises(ValueError):
        download_headers(filename, content_type="text/csv")


def test_download_headers_use_safe_ascii_and_rfc5987_names():
    """Unicode display names remain encoded, not inserted as unsafe raw headers."""
    headers = download_headers('parish "é".csv', content_type="text/csv")
    assert (
        "filename*=UTF-8''parish%20%22%C3%A9%22.csv" in headers["Content-Disposition"]
    )
    assert headers["Cache-Control"] == "no-store"
    with pytest.raises(ValueError):
        download_headers("file.html", content_type="text/html")
