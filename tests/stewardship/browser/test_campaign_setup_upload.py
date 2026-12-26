"""Last year's starting file (#527) in a browser.

The pages are ``campaign_setup_upload_components``'. Start fresh is chosen, so the
file field and Check this file wait; choosing the other moves nothing. The upload is
in place with its token in the header. A refused file is said at its field while the
campaign's own form keeps what was typed, and a busy site is said beside the button
with the file still chosen. The file's page reads its names out as words, whatever
they are, and Start fresh asks first and then brings the choices back.
"""

import pytest

from .campaign_setup_upload_components import (
    BUSY,
    CUT_OFF,
    FOUND,
    HOSTILE,
    MANY,
    MAX_BYTES,
    NAME,
    NONE,
    REFUSED,
    START,
    UPLOAD,
)
from .test_components import axe_violations
from .waits import same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
PARTS = [
    "#campaign-start-fresh",
    "#campaign-start-file",
    "#campaign-setup-input",
    "#campaign-setup-form [type=submit]",
    "#campaign-setup-hint",
    "#settings-form",
]


def expect(target):
    """Playwright's ``expect``, imported only in a test that runs: the database shards
    collect this file without having Playwright."""
    from playwright.sync_api import expect as playwright_expect

    return playwright_expect(target)


def button(page):
    """Check this file."""
    return page.get_by_role("button", name="Check this file")


def places(page):
    """Where the choices, the field, the button, its hint and the form stand."""
    return [page.locator(part).bounding_box() for part in PARTS]


def choose(page, tmp_path, size=100):
    """Choose a file of this size, under a name of its own."""
    path = tmp_path / f"stewardship-campaign-setup-{size}.json"
    path.write_bytes(b"{" + b" " * (size - 2) + b"}")
    page.locator("#campaign-setup-input").set_input_files(str(path))
    return path.name


def ready(page, tmp_path, address):
    """The page with the second choice made and a file chosen."""
    page.goto(address)
    page.get_by_label("Start from last year's file").check()
    return choose(page, tmp_path)


def test_choosing_moves_nothing_and_the_button_waits(page, component_origin, tmp_path):
    """Its hint says for what, at each step."""
    page.goto(component_origin + START)
    hint = page.locator("#campaign-setup-hint")
    field = page.locator("#campaign-setup-input")
    expect(page.get_by_label("Start fresh")).to_be_checked()
    expect(field).to_be_disabled()
    expect(button(page)).to_be_disabled()
    expect(hint).to_have_text("Choose “Start from last year’s file” to check a file.")
    before = places(page)

    page.get_by_label("Start from last year's file").check()
    expect(field).to_be_enabled()
    expect(button(page)).to_be_disabled()
    expect(hint).to_have_text("Choose the file first.")
    assert same_place(places(page), before)

    choose(page, tmp_path, MAX_BYTES + 1)
    expect(button(page)).to_be_disabled()
    expect(hint).to_contain_text("larger than 28 MB")
    assert same_place(places(page), before)
    choose(page, tmp_path)
    expect(button(page)).to_be_enabled()
    expect(hint).to_have_text("")
    assert same_place(places(page), before)

    page.get_by_label("Start fresh").check()
    expect(field).to_be_disabled()
    expect(button(page)).to_be_disabled()
    assert same_place(places(page), before)


def test_a_checked_file_opens_its_page(page, component_origin, tmp_path):
    """The upload has its token in the header, which the view asks for."""
    name = ready(page, tmp_path, component_origin + START)
    reads = []
    page.on(
        "response",
        lambda answer: answer.url.endswith(FOUND) and reads.append(answer.status),
    )
    with page.expect_request(lambda request: request.method == "POST") as sent:
        button(page).click()
    page.wait_for_url(f"**{FOUND}")
    # The page was read once: the script didn't follow the redirect as well.
    assert reads == [200]
    request = sent.value
    assert request.url.endswith(UPLOAD)
    assert request.headers["x-csrftoken"]
    assert "multipart/form-data" in request.headers["content-type"]
    assert name
    expect(page.get_by_role("heading", name=NAME)).to_be_visible()


def test_a_refused_file_is_said_at_its_field(
    page, axe_source, component_origin, tmp_path
):
    """Focus goes to the summary, whose link leads to the field, and what was typed
    in the campaign's own form stays."""
    ready(page, tmp_path, component_origin + f"{START}-refused")
    typed = page.locator("#settings-form [name=name]")
    typed.fill("Annual stewardship")
    button(page).click()
    error = page.locator("#campaign-setup-input_error")
    expect(error).to_have_text(REFUSED)
    expect(page.locator("[data-error-summary]")).to_be_focused()
    expect(page.locator("#campaign-setup-input")).to_have_attribute(
        "aria-invalid", "true"
    )
    expect(page.get_by_label("Start from last year's file")).to_be_checked()
    expect(typed).to_have_value("Annual stewardship")
    assert page.url.endswith(f"{START}-refused")
    assert axe_violations(page, axe_source) == []
    # Another file clears the refusal and can be sent.
    choose(page, tmp_path, 120)
    expect(error).to_be_hidden()
    expect(button(page)).to_be_enabled()


@pytest.mark.parametrize("answer", ["proxy", "none"])
def test_an_upload_that_broke_off_is_said_at_the_field(
    page, axe_source, component_origin, tmp_path, answer
):
    """The proxy's own answer or none at all: the file stays, and can be sent again."""
    name = ready(page, tmp_path, component_origin + f"{START}-cut")
    if answer == "none":
        page.route(f"**{UPLOAD}?cut", lambda route: route.abort())
    button(page).click()
    field = page.locator("#campaign-setup-input")
    expect(page.locator("#campaign-setup-input_error")).to_have_text(CUT_OFF)
    expect(field).to_be_focused()
    expect(field).to_have_attribute("aria-invalid", "true")
    assert name in field.input_value()
    expect(button(page)).to_be_enabled()
    expect(page.locator("[data-in-place-error]")).to_have_count(0)
    assert axe_violations(page, axe_source) == []


def test_the_rest_of_a_long_list_is_one_step_away(page, component_origin):
    """Hundreds of things: the first ones are in sight, the last ones open."""
    page.goto(component_origin + f"{FOUND}-many")
    last = MANY - 1
    for words in (f"Ministry {last}", f"Report email: Letter {last}"):
        hidden = page.get_by_text(words, exact=True)
        expect(hidden).to_be_hidden()
        more = page.locator("details", has=hidden)
        more.get_by_text(f"And {MANY - 20} more", exact=True).click()
        expect(hidden).to_be_visible()


def test_a_busy_site_is_said_and_the_file_stays_chosen(
    page, component_origin, tmp_path
):
    """The second person tries again without choosing again."""
    name = ready(page, tmp_path, component_origin + f"{START}-busy")
    button(page).click()
    expect(
        page.locator("#campaign-setup-form [data-in-place-refusal]")
    ).to_contain_text(BUSY)
    assert name in page.locator("#campaign-setup-input").input_value()
    expect(button(page)).to_be_enabled()


@pytest.mark.parametrize(
    "path",
    [
        START,
        f"{START}-kept",
        FOUND,
        f"{FOUND}-mixed",
        f"{FOUND}-not-loaded",
        f"{FOUND}-unusable",
        f"{FOUND}-reading",
        f"{FOUND}-many",
        NONE,
        f"{NONE}-waiting",
    ],
)
def test_each_page_is_accessible_and_keeps_its_width(
    page, axe_source, component_origin, path
):
    """No violation, no sideways scrolling, and no script of the file runs."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + path)
    for summary in page.locator("#campaign-setup-file summary").all():
        summary.click()
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert not failures and page.evaluate("window.hacked === undefined")


def test_names_that_are_markup_are_words(page, component_origin):
    """In a question's words, a Ministry's name and the campaign's."""
    page.goto(component_origin + f"{FOUND}-mixed")
    expect(page.locator("#campaign-setup-file img")).to_have_count(0)
    page.locator("summary", has_text="Your own questions").click()
    expect(page.get_by_role("listitem").filter(has_text=HOSTILE).first).to_be_visible()


def test_start_fresh_asks_first_and_brings_the_choices_back(page, component_origin):
    """In place: the page isn't loaded again."""
    page.goto(component_origin + FOUND)
    page.evaluate("window.notReloaded = true")
    opener = page.locator("#campaign-setup-discard button")
    opener.click()
    dialog = page.get_by_role("dialog", name="Start fresh?")
    expect(dialog).to_contain_text("The site forgets this file")
    dialog.get_by_role("button", name="Cancel").click()
    expect(opener).to_be_focused()
    opener.click()
    dialog.get_by_role("button", name="Forget the file").click()
    expect(page.locator("#campaign-setup-form")).to_be_visible()
    expect(page.get_by_role("heading", name=NAME)).to_have_count(0)
    expect(page.locator("#campaign-start-heading")).to_be_focused()
    # The form that came with the region is wired.
    page.get_by_label("Start from last year's file").check()
    expect(page.locator("#campaign-setup-input")).to_be_enabled()
    assert page.evaluate("window.notReloaded === true")
