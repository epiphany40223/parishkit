"""What the HTML content editor offers for each text, and its sheet (#3268).

The browser tests (``browser/test_editor_tools.py``) cover what the tools do.
"""

import re
from pathlib import Path

import pytest

from parishkit.stewardship.accounts.content_defaults import default_data
from parishkit.stewardship.accounts.content_editor import (
    SIGNED_OUT_PAGES,
    editor_tools,
)
from parishkit.stewardship.accounts.content_forms import (
    EMAIL_LABELS,
    PAGE_LABELS,
    SAMPLE_FAMILY,
    ContentForm,
)
from parishkit.stewardship.mail_layout import SHARED
from parishkit.stewardship.web.buttons import email_button_styles
from parishkit.stewardship.web.content import (
    ADMIN_DIGEST_PLACEHOLDERS,
    PLACEHOLDERS,
    validate_admin_digest_content,
    validate_receipt_content,
)
from parishkit.stewardship.web.design_tokens import RADII, REM_PX, hex6

STATIC = (
    Path(__file__).parents[2] / "src/parishkit/stewardship/accounts/static/stewardship"
)
SHEET = (STATIC / "content-editor-v1.css").read_text(encoding="utf-8")
PARISHKIT_DIR = Path(__file__).parents[2] / "src/parishkit/ui/static/parishkit"
PARISHKIT = (PARISHKIT_DIR / "parishkit.css").read_text(encoding="utf-8")


def listed(tools):
    """The names the Placeholder list offers."""
    return {choice.name for group in tools.groups for choice in group.choices}


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_a_family_email_offers_everything_and_needs_the_code_and_link(slot):
    """Only an invitation or reminder has the button to the Family's form,
    the send's count and something it must include."""
    tools = editor_tools("email", slot)
    assert listed(tools) == PLACEHOLDERS - {"family_member_names"}
    assert set(tools.known) == PLACEHOLDERS
    assert [name for name, _label in tools.needs] == ["family_url", "family_code"]
    assert [group.key for group in tools.groups if group.button] == ["family"]
    assert tools.button and tools.sheet == "email"


def test_every_offered_name_is_accepted_where_it_is_offered():
    """Inserting anything the list offers is never refused: the form accepts
    every default text with each offered placeholder added, a receipt and a
    report's introduction included."""
    for kind, slot in [
        *(("page", slot) for slot in PAGE_LABELS if slot != "submission_confirmation"),
        *(("email", slot) for slot in ("initial", "reminder", "confirmation")),
    ]:
        extra = " ".join(
            "{{ " + name + " }}" for name in sorted(listed(editor_tools(kind, slot)))
        )
        data = default_data(kind, slot) | {"base_digest": "a" * 64}
        data["html"] += f"<p>{extra}</p>"
        form = ContentForm(data, kind=kind, slot=slot)
        assert form.is_valid(), (kind, slot, form.errors)
    receipt = " ".join(
        "{{ " + name + " }}" for name in listed(editor_tools("email", "confirmation"))
    )
    validate_receipt_content("", receipt, receipt)
    report = editor_tools("report", None)
    assert listed(report) == ADMIN_DIGEST_PLACEHOLDERS
    words = " ".join("{{ " + name + " }}" for name in listed(report))
    validate_admin_digest_content("", words, words)
    assert not report.button and not report.needs and report.sheet == "report"


def test_a_page_is_offered_nothing_it_would_show_empty():
    """The code and the two addresses mean nothing on a page, and one shown
    before sign-in knows no Family."""
    welcome = listed(editor_tools("page", "welcome"))
    assert "family_name" in welcome
    assert not welcome & {"family_code", "family_url", "generic_family_url"}
    assert editor_tools("page", "welcome").sheet == "page"
    for slot in SIGNED_OUT_PAGES:
        tools = editor_tools("page", slot)
        assert listed(tools) and not listed(tools) & {
            *SAMPLE_FAMILY,
            "pronoun",
            "financial_period",
        }
        assert tools.sheet == "card" and tools.button
        # What it accepts is unchanged, so an older text is never marked wrong.
        assert "family_name" in tools.known


def test_every_slot_has_tools():
    """No page or email, retired ones included, breaks the editor."""
    for kind, labels in (("page", PAGE_LABELS), ("email", EMAIL_LABELS)):
        for slot in labels:
            tools = editor_tools(kind, slot)
            assert tools.groups and all(
                choice.label and choice.example
                for group in tools.groups
                for choice in group.choices
            )


def test_the_image_sizes_fit_the_text_they_are_in():
    """Full width is the email's text or the Family form's, as the sheets have
    it; a report email's Introduction refuses images, so it offers none."""
    for kind, slot, full, sheet, sides in (
        ("email", "initial", 534, 600 - 2, 32),
        ("page", "welcome", 640, 42 * REM_PX, 16),
        ("page", "login_help", 640, None, None),
    ):
        sizes = editor_tools(kind, slot).sizes
        assert [key for key, _label, _width in sizes] == ["small", "medium", "full"]
        assert [width for *_rest, width in sizes] == [180, 340, full]
        assert sheet is None or full == sheet - 2 * sides
    assert editor_tools("report", None).sizes == ()
    with pytest.raises(ValueError):
        validate_admin_digest_content("", '<img src="{{ file.a }}" alt="">', "")


def test_a_link_can_lead_only_where_the_text_may_name():
    """The Link dialog's choices are what the server accepts: every text may
    name the parish's two pages, a Family email the sign-in page too (#4400),
    and a report email no hosted file."""
    everywhere = ("web", "mail", "giving", "website")
    for kind, labels in (("page", PAGE_LABELS), ("email", EMAIL_LABELS)):
        for slot in labels:
            links = editor_tools(kind, slot).links
            own = ("signin",) if kind == "email" else ()
            assert links == ("web", "mail", "file", "giving", "website", *own)
    assert editor_tools("report", None).links == everywhere
    validate_admin_digest_content(
        "",
        '<a href="{{ online_giving_url }}">a</a><a href="{{ parish_website }}">b</a>',
        "",
    )
    with pytest.raises(ValueError):
        validate_admin_digest_content("", '<a href="{{ file.a }}">a</a>', "")


def value(name, css=SHEET):
    """The first value a sheet gives a custom property."""
    return re.search(rf"--{name}: ([^;]+);", css)[1]


def test_the_email_sheet_wears_the_sent_emails_colours_and_shapes():
    """The writing area repeats the sent email's look, which no stylesheet
    can read from Python, so this holds the two together."""
    assert value("mail-ink") == SHARED.text
    assert value("mail-border") == SHARED.card_border == SHARED.quote_rule
    assert value("mail-link") == SHARED.link
    assert value("mail-quote") == SHARED.quote_text
    assert hex6(value("sheet-paper")) == "#ffffff"
    background, cell, link = email_button_styles("primary")
    assert value("mail-accent") == background
    button = re.search(r"\[data-editor-button\] a \{([^}]+)\}", SHEET)[1]
    for part in ("padding:10px 20px", "line-height:20px"):
        assert part in link and part.replace(":", ": ") in button
    assert "border:2px solid" in cell and "border: 2px solid" in button
    radius = f"{round(float(RADII['radius'][:-3]) * REM_PX)}px"
    assert SHARED.card_radius == radius and f"border-radius: {radius}" in SHEET
    assert "max-width: 600px" in SHEET and "padding: 28px 32px" in SHEET
    for tag, declared in SHARED.tag_styles().items():
        rule = {"p": r":is\(p, ul, ol\)", "ul": r":is\(ul, ol\)", "ol": None}.get(
            tag, tag
        )
        if rule is None:
            continue
        drawn = re.search(rf"\.editor-sheet {rule} \{{([^}}]+)\}}", SHEET)[1]
        size = re.search(r"font-size:(\d+px)", declared)
        assert size is None or f"font-size: {size[1]}" in drawn, tag


def test_the_page_sheet_has_the_pages_light_colours():
    """A page's sheet is white in both schemes, so it names the light values
    of the family's tokens and of Stewardship's accent."""
    accent = (STATIC / "stewardship-accent.css").read_text(encoding="utf-8")
    for name, token, css in (
        ("page-ink", "text", PARISHKIT),
        ("page-border", "border", PARISHKIT),
        ("page-link", "accent-text", accent),
    ):
        assert value(token, css).startswith(f"light-dark({value(name)},"), name


def test_the_page_sheet_draws_a_button_as_a_page_does():
    """The portal's primary button at the Family pages' comfortable size (#3357),
    in the light values, as the sheet is white in both schemes."""
    accent = (STATIC / "stewardship-accent.css").read_text(encoding="utf-8")
    assert value("accent", accent).startswith(f"light-dark({value('page-link')},")
    comfortable = (PARISHKIT_DIR / "comfortable.css").read_text(encoding="utf-8")
    [drawn] = re.findall(
        r"editor-sheet-card\) \[data-editor-button\] a \{([^}]+)\}", SHEET
    )
    portal = re.search(r"\n\.btn \{([^}]+)\}", PARISHKIT)[1]
    for part, token, css in (
        ("min-height", "control-h", comfortable),
        ("border-radius", "radius", PARISHKIT),
    ):
        assert f"{part}: var(--{token})" in portal
        assert f"{part}: {value(token, css)}" in drawn
    assert "font-weight: 500" in portal and "font-weight: 500" in drawn
    assert "padding: 0 var(--s4)" in portal and "padding: .5rem 1rem" in drawn
    assert value("s4", PARISHKIT) == "1rem"
    for part in ("background: var(--page-link)", "border: 1px solid var(--page-link)"):
        assert part in drawn


def test_only_converted_pages_load_the_editors_sheet():
    """It names the family's buttons and tokens, which no classic page has;
    test_button_guard.py and test_design_tokens.py leave it out for that."""
    from .test_converted_pages import ALL_TEMPLATES, CONVERTED, source

    users = {
        name
        for name in ALL_TEMPLATES
        if "stewardship/content-editor-v1" in source(name)
    }
    assert users == {
        "content-settings.html",
        "own-page-add.html",
        "report-email-entry.html",
    }
    assert users <= set(CONVERTED)
