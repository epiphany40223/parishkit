"""Last year's starting file (#527) in a browser.

The pages are ``campaign_setup_upload_components``'. Start fresh is chosen, so the
file field and Check this file wait; choosing the other moves nothing. The upload is
in place with its token in the header. A refused file is said at its field while the
campaign's own form keeps what was typed, and a busy site is said beside the button
with the file still chosen. The file's page reads its names out as words, whatever
they are, and Start fresh asks first and then brings the choices back.
"""

import pytest

from .campaign_create_components import posted_fields
from .campaign_setup_upload_components import (
    ADDRESS,
    BUSY,
    CREATE_FROM,
    CUT_OFF,
    FOUND,
    FROM_REVIEW,
    HOSTILE,
    LATER,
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
LOOKS = ("palette", "date_format", "logos")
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


def test_checking_a_file_asks_before_typing_is_lost(
    page, axe_source, component_origin, tmp_path
):
    """The file fills the form in anew (#4465). Stay changes nothing and gives focus
    back, and Discard and check sends the file once."""
    ready(page, tmp_path, component_origin + START)
    name = page.locator("#settings-form [name=name]")
    name.fill("Annual stewardship")
    posts = []
    page.on("request", lambda one: one.method == "POST" and posts.append(one.url))
    dialog = page.get_by_role(
        "dialog", name="Discard your changes and check this file?"
    )
    button(page).click()
    expect(dialog).to_contain_text("If the file can be used, its settings take their")
    expect(dialog.get_by_role("button", name="Stay")).to_be_focused()
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Stay").click()
    expect(dialog).to_be_hidden()
    expect(button(page)).to_be_focused()
    expect(name).to_have_value("Annual stewardship")
    assert not posts
    button(page).click()
    dialog.get_by_role("button", name="Discard and check").click()
    page.wait_for_url(f"**{FOUND}")
    assert len(posts) == 1


@pytest.mark.parametrize("change", ["none", "undone", "box", "select"])
def test_only_a_change_in_the_form_asks(page, component_origin, tmp_path, change):
    """A form as it was drawn is left at once, also with the browser's own time zone
    chosen by the page script; a tick or another choice counts as typing."""
    ready(page, tmp_path, component_origin + START)
    if change == "undone":
        page.locator("#settings-form [name=name]").fill("Annual stewardship")
        page.locator("#settings-form [name=name]").fill("")
    if change == "box":
        page.locator("#settings-form [name=ministry]").click()
    if change == "select":
        zones = page.locator("#id_timezone")
        here = zones.input_value()
        other = "America/Chicago" if here != "America/Chicago" else "America/Denver"
        zones.select_option(other)
    button(page).click()
    if change in ("none", "undone"):
        page.wait_for_url(f"**{FOUND}")
    else:
        expect(page.locator("#campaign-file-discard")).to_be_visible()


def test_a_refused_file_is_said_at_its_field(
    page, axe_source, component_origin, tmp_path
):
    """Focus goes to the summary, whose link leads to the field, and what was typed
    in the campaign's own form stays."""
    ready(page, tmp_path, component_origin + f"{START}-refused")
    typed = page.locator("#settings-form [name=name]")
    typed.fill("Annual stewardship")
    button(page).click()
    page.get_by_role("button", name="Discard and check").click()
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
    gone = f"Ministry {last} (no longer in ParishSoft)"
    for words in (gone, f"Report email: Letter {last}"):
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
        CREATE_FROM,
        f"{CREATE_FROM}-changed",
        f"{CREATE_FROM}-refused",
        f"{CREATE_FROM}-reading",
        FOUND,
        f"{FOUND}-mixed",
        f"{FOUND}-not-loaded",
        f"{FOUND}-unusable",
        f"{FOUND}-reading",
        f"{FOUND}-many",
        LATER,
        f"{LATER}-schedules",
        f"{LATER}-none",
        f"{LATER}-reading",
        f"{LATER}-unusable",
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
    for summary in page.locator(".campaign-setup-page summary").all():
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


@pytest.mark.parametrize(
    ("path", "step", "order"),
    [
        (LATER, "Pages and emails", "First add what Dates and mail schedules suggests"),
        (f"{LATER}-schedules", "Dates and mail schedules", "Add yourself what you"),
    ],
)
def test_the_lists_can_only_be_read_once_the_campaign_exists(
    page, component_origin, path, step, order
):
    """All three, no button or form of the file's, and the way back to the step that
    the page was opened from."""
    page.goto(component_origin + path)
    panel = page.locator(".campaign-setup-page")
    expect(panel.get_by_role("heading", level=2)).to_have_text(
        ["Please check", "Not suggested from last year", "Not taken over"]
    )
    expect(panel.get_by_text("It holds:").first).to_be_visible()
    expect(panel.get_by_text(order)).to_be_visible()
    expect(panel.locator("form, button, img")).to_have_count(0)
    expect(page.locator("[data-campaign-step-back]")).to_have_text(f"Return to {step}")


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


def test_another_file_is_chosen_on_the_kept_ones_page(page, component_origin, tmp_path):
    """No choice is left there: the field waits for nothing."""
    page.goto(component_origin + FOUND)
    page.get_by_role("link", name="Choose another file").click()
    expect(page.locator("#campaign-setup-form [type=radio]")).to_have_count(0)
    expect(page.locator("#campaign-setup-input")).to_be_enabled()
    expect(button(page)).to_be_disabled()
    choose(page, tmp_path)
    with page.expect_request(lambda request: request.method == "POST") as sent:
        button(page).click()
    assert sent.value.url.endswith(UPLOAD)


def fresh_is_ready(page):
    """Fill in what a fresh campaign needs, so that only the choice can hold it."""
    page.get_by_label("Campaign name").fill("Our stewardship")
    page.get_by_label("Stewardship year label").fill("2056")
    page.get_by_label("Campaign start date").fill("2055-10-01")
    page.get_by_label("Campaign end date").fill("2055-10-31")


def test_no_fresh_campaign_while_the_file_is_chosen(page, component_origin):
    """It would be the site's only one. Nothing moves, and Start fresh goes on."""
    page.goto(component_origin + START)
    fresh_is_ready(page)
    create = page.locator("[data-campaign-create]")
    expect(create).to_be_enabled()
    before = create.bounding_box()
    page.get_by_label("Start from last year's file").check()
    expect(create).to_be_disabled()
    expect(page.locator("#settings-complete-hint")).to_have_text(
        "Check last year's file above first, or choose Start fresh there."
    )
    after = create.bounding_box()
    assert (before["width"], before["height"]) == (after["width"], after["height"])
    page.locator("#campaign-start-fresh").check()
    expect(create).to_be_enabled()
    expect(page.locator("#settings-complete-hint")).to_have_text("")


def test_the_choice_is_sent_with_the_campaign(page, component_origin):
    """By the browser itself, so the server can refuse it without a script. The
    upload doesn't send it."""
    page.goto(component_origin + START)
    page.get_by_label("Start from last year's file").check()
    sent = page.evaluate(
        "['settings-form', 'campaign-setup-form'].map((id) =>"
        " new FormData(document.getElementById(id)).get('start'))"
    )
    assert sent == ["file", None]


def test_a_refused_file_still_holds_the_campaign(page, component_origin, tmp_path):
    """The choices are drawn again, with the file chosen."""
    page.goto(component_origin + f"{START}-refused")
    fresh_is_ready(page)
    page.get_by_label("Start from last year's file").check()
    choose(page, tmp_path)
    button(page).click()
    page.get_by_role("button", name="Discard and check").click()
    expect(page.locator("#campaign-setup-input_error")).to_contain_text(REFUSED)
    expect(page.locator("[data-campaign-create]")).to_be_disabled()
    page.locator("#campaign-start-fresh").check()
    expect(page.locator("[data-campaign-create]")).to_be_enabled()


def test_leaving_a_changed_form_asks_first(page, component_origin):
    """The file would fill it in anew. An untouched one is left at once."""
    page.goto(component_origin + CREATE_FROM)
    page.route(f"**{ADDRESS}", lambda route: route.fulfill(body="the file's page"))
    link = page.get_by_role("link", name="See what is in the file")
    page.get_by_label("Campaign name").fill("Another name")
    link.click()
    dialog = page.get_by_role("dialog", name="Discard your changes and go back?")
    dialog.get_by_role("button", name="Stay").click()
    expect(page.get_by_label("Campaign name")).to_have_value("Another name")
    page.goto(component_origin + CREATE_FROM)
    link.click()
    page.wait_for_url(f"**{ADDRESS}")


def test_the_workgroup_is_sent_only_when_ticked(page, component_origin):
    """It stands under the Families, whom it is about."""
    page.goto(component_origin + f"{CREATE_FROM}-changed")
    box = page.get_by_label("as the No-reminders WorkGroup")
    sent = (
        "new FormData(document.getElementById('settings-form')).get('setup_workgroup')"
    )
    expect(box).not_to_be_checked()
    assert page.evaluate(sent) is None
    box.check()
    assert page.evaluate(sent) == "on"


def test_use_this_file_waits_for_parishsoft(page, component_origin):
    """Unavailable with its reason, and no other file can be chosen (UI-R-013)."""
    page.goto(component_origin + f"{FOUND}-not-loaded")
    use = page.get_by_role("button", name="Use this file")
    expect(use).to_have_attribute("aria-disabled", "true")
    expect(use).to_have_accessible_description(
        "You can use it once ParishSoft's data is loaded "
        "and no campaign work is running."
    )
    expect(page.get_by_role("link", name="Choose another file")).to_have_count(0)
    expect(page.locator("#campaign-setup-form")).to_have_count(0)


def test_use_this_file_opens_the_filled_in_form(page, component_origin):
    """Nothing is missing, so the campaign can be reviewed at once. Last year's
    choices stay as they are when the page script starts."""
    page.goto(component_origin + FOUND)
    page.get_by_role("link", name="Use this file").click()
    page.wait_for_url(f"**{CREATE_FROM}")
    expect(page.get_by_label("Campaign start date")).to_have_value("2055-09-30")
    expect(page.get_by_label("Campaign end date")).to_have_value("2055-10-30")
    expect(page.locator("#id_timezone")).to_have_value("America/New_York")
    expect(page.locator("#families-mode-advanced")).to_be_checked()
    expect(page.locator("#id_ministry_duids")).to_have_values(["7", "12"])
    expect(page.locator("#id_financial_start")).to_have_value("2056-01-01")
    expect(page.locator("[data-campaign-create]")).to_be_enabled()


def on_the_page(page):
    """Where each part of the look stands, however far the page is scrolled."""
    down = page.evaluate("window.scrollY")
    boxes = [page.locator(f"#id_look_{part}").bounding_box() for part in LOOKS]
    return [box | {"y": box["y"] + down} for box in boxes]


def test_choosing_a_look_moves_nothing(page, component_origin):
    """This site's own is chosen, and both are always drawn (UI-R-011)."""
    page.goto(component_origin + CREATE_FROM)
    chosen = [page.locator(f"#id_look_{part}_1") for part in LOOKS]
    for logo in page.locator(".setup-look-logo").all():
        expect(logo).to_have_js_property("complete", True)
    places = on_the_page(page)
    for part in LOOKS:
        expect(page.locator(f"#id_look_{part}_0")).to_be_checked()
    for radio in chosen:
        radio.check()
        expect(radio).to_be_checked()
    assert same_place(on_the_page(page), places)


def test_the_review_says_what_comes_from_the_file(page, axe_source, component_origin):
    """The form sends which file it was filled in from, and Apply that it was one."""
    page.goto(component_origin + CREATE_FROM)
    with page.expect_response(component_origin + FROM_REVIEW) as answered:
        page.evaluate("path => fetch(path)", FROM_REVIEW)
    body = answered.value.text()
    posts = []

    def answer(route):
        """The review for the form's post; then Apply's, which is only kept."""
        if route.request.method != "POST":
            return route.fallback()
        posts.append(posted_fields(route.request))
        if len(posts) == 1:
            return route.fulfill(status=200, content_type="text/html", body=body)
        return route.fulfill(status=409, content_type="application/json", body="{}")

    page.route(f"**{CREATE_FROM}", answer)
    page.locator("#id_look_palette_1").check()
    page.locator("[data-campaign-create]").click()
    dialog = page.get_by_role("dialog", name="Create the campaign?")
    expect(dialog).to_contain_text("9 pages and emails come from last year's file")
    expect(dialog).to_contain_text(
        "The whole site gets last year's look: Colors, Logos."
    )
    expect(dialog).to_contain_text("Financial stewardship")
    assert axe_violations(page, axe_source) == []
    with page.expect_request(lambda request: request.method == "POST"):
        dialog.get_by_role("button", name="Apply").click()
    first, second = posts
    assert first["setup_version"] == ["3"] and first["setup_sha256"] == ["a" * 64]
    assert first["look_palette"] == ["last_year"] and first["look_logos"] == ["here"]
    assert "setup_workgroup" not in first
    assert second["from_file"] == ["1"]
