"""The question before Open form ends another form with unsent answers (#4353).

Two real tabs of one browser: a Family form that Open form opened, with its
own scripts, and an Admin page that offers Open form. They share nothing but
the words "ask", "unsent", "opened" and "sent" (the reports spec, "Open
form"). The click's part in opening the tab is proved only in engines that have
``navigator.userActivation``; elsewhere ``ACTIVE`` notes "unknown".
"""

import pytest

from .test_components import axe_violations
from .test_family_pages import paged_form
from .test_family_response import expect, prepare, review, show
from .timeline_components import STAFF
from .user_timeline_components import FAMILIES
from .waits import closes, eventually, focused, hidden, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PLACES = {"directory": "/family-directory", "timeline": STAFF, "user": FAMILIES}
QUESTION = (
    "A form that isn't finished is open in another tab. Opening this one ends "
    "it, and answers not yet submitted there are lost."
)
# What the other tabs say, heard in the Admin page from before its own script
# runs. This second channel also hears the page's own "ask", which is left out.
LISTEN = """window.heard = [];
  window.ear = new BroadcastChannel("parish-open-form");
  window.ear.onmessage = ({data}) => data !== "ask" && window.heard.push(data);"""
# Whether the dialog's submit() still counts as the person's own click, which
# is what lets it open a tab: the tests' browsers block no pop-ups themselves.
ACTIVE = """() => { const submit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    window.byClick = navigator.userActivation?.isActive ?? "unknown";
    submit.call(this); }; }"""
# Longer than the pages wait for an answer (WAIT in open-form-ask-v1.js).
SETTLED = 450


def typed(page, origin, **options):
    """A form of Open form's in ``page`` with a pledge typed, not submitted."""
    prepare(page, origin, **({"assisted": "named", "form": paged_form()} | options))
    show(page, page.get_by_label("Annual pledge in dollars")).fill("120")


def submit(page):
    """Complete the typed pledge (how often, and how) and submit the form."""
    page.get_by_label("Pledge frequency").select_option("annual")
    page.get_by_label("I will send a check", exact=True).check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()


def admin_page(page, origin, place="directory"):
    """An Admin page in another tab, its Open form button, and what was posted."""
    page.context.route(
        "**/open-form/",
        lambda route: route.fulfill(content_type="text/html", body="<p>Handed off</p>"),
    )
    posts = []
    page.context.on(
        "request", lambda sent: "/open-form/" in sent.url and posts.append(sent)
    )
    admin = page.context.new_page()
    admin.add_init_script(LISTEN)
    admin.goto(origin + PLACES[place])
    return admin, admin.locator("form[data-open-form] button").first, posts


def point_at(admin, button):
    """Bring the pointer onto the button from elsewhere, which asks the tabs,
    once an earlier ask has run out: while one waits, no other is sent."""
    admin.wait_for_timeout(SETTLED)
    admin.evaluate("window.heard = []")
    admin.mouse.move(0, 0)
    button.hover()


def answered(admin, button):
    """Point at the button, and wait until the form's tab has answered."""
    point_at(admin, button)
    eventually(admin, "() => window.heard.includes('unsent')")


@pytest.mark.parametrize("place", list(PLACES))
def test_it_asks_before_ending_a_form_with_unsent_answers(
    page, component_origin, axe_source, place
):
    """Wherever Open form is offered: Cancel and Escape open nothing and give
    the focus back; Open this form opens the tab by the person's own click."""
    typed(page, component_origin)
    admin, button, posts = admin_page(page, component_origin, place)
    answered(admin, button)
    dialog = admin.locator("#open-form-ask")
    for leave in ("Cancel", "Escape"):
        button.click()
        visible(dialog)
        expect(dialog).to_have_accessible_name("Open this form?")
        expect(dialog).to_have_accessible_description(QUESTION)
        cancel = dialog.get_by_role("button", name="Cancel", exact=True)
        focused(cancel)
        if leave == "Cancel":
            for width in (320, 1366):
                admin.set_viewport_size({"width": width, "height": 768})
                assert admin.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
                assert axe_violations(admin, axe_source) == []
            closes(dialog, cancel.click)
        else:
            closes(dialog, lambda: admin.keyboard.press("Escape"))
        focused(button)
    assert posts == [] and len(page.context.pages) == 2

    button.click()
    visible(dialog)
    admin.evaluate(ACTIVE)
    with page.context.expect_page() as opened:
        dialog.get_by_role("button", name="Open this form", exact=True).click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(dialog)
    assert admin.evaluate("window.byClick") in (True, "unknown")
    assert len(posts) == 1 and posts[0].method == "POST"
    # Only these words ever pass, and the form is as it was.
    assert set(admin.evaluate("window.heard")) == {"unsent"}
    expect(page.get_by_label("Annual pledge in dollars")).to_have_value("120")


@pytest.mark.parametrize(
    "change",
    {
        # What an in-place redraw does to a row: the same markup, new elements.
        "redrawn": "form.replaceWith(form.cloneNode(true))",
        # A row filtered away.
        "gone": "form.remove()",
    }.items(),
    ids=["redrawn", "gone"],
)
def test_a_row_changed_while_the_question_is_open_still_opens_its_form(
    page, component_origin, change
):
    """The clicked form leaves the page, and a browser submits no such form
    (#4392): the button still opens that Family's form, once."""
    typed(page, component_origin)
    admin, button, posts = admin_page(page, component_origin)
    answered(admin, button)
    action = admin.locator("form[data-open-form]").first.get_attribute("action")
    button.click()
    dialog = admin.locator("#open-form-ask")
    visible(dialog)
    admin.evaluate(
        "() => document.querySelectorAll('form[data-open-form]')"
        f".forEach((form) => {change[1]})"
    )
    with page.context.expect_page() as opened:
        dialog.get_by_role("button", name="Open this form", exact=True).click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(dialog)
    assert len(posts) == 1 and posts[0].method == "POST"
    assert posts[0].url.endswith(action)


def test_a_click_soon_after_loading_asks_too(page, component_origin):
    """The answer counts as soon as it comes, not at the end of the wait."""
    typed(page, component_origin)
    admin, button, posts = admin_page(page, component_origin)
    eventually(admin, "() => window.heard.includes('unsent')")
    button.click()
    visible(admin.locator("#open-form-ask"))
    assert posts == []


def opens_unasked(admin, button):
    """Press the button: the new tab opens at once, without the question."""
    with admin.context.expect_page() as opened:
        button.click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(admin.locator("#open-form-ask"))
    opened.value.close()


@pytest.mark.parametrize("ended", [True, False])
def test_a_hidden_form_is_asked_about_only_while_its_session_lasts(
    page, component_origin, ended
):
    """Another form's opening makes the half-typed one check its session once,
    though hidden: ended, it shows so and is asked about no more; still good
    (the other tab was only loaded again), it goes on answering."""
    typed(page, component_origin)
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => true})")
    beats = []

    def beat(route):
        """The server's answer to the half-typed form from now on."""
        beats.append(route.request)
        if ended:
            route.fulfill(status=403, body="Forbidden")
        else:
            route.fulfill(json={"recorded": True})

    page.route("**/family/presence", beat)
    admin, button, _ = admin_page(page, component_origin)
    answered(admin, button)
    other = page.context.new_page()
    prepare(other, component_origin, assisted="online")
    recorded(page, beats, 1)
    screen = page.locator("#session-expired")
    if ended:
        visible(screen)
        point_at(admin, button)
        admin.wait_for_timeout(SETTLED)
        opens_unasked(admin, button)
    else:
        answered(admin, button)
        button.click()
        visible(admin.locator("#open-form-ask"))
        hidden(screen)
        expect(page.get_by_label("Annual pledge in dollars")).to_have_value("120")
    assert len(beats) == 1


def test_a_submit_leaves_the_other_unsent_form_asked_about(page, component_origin):
    """Two half-typed forms, one submitted: the other one still counts."""
    typed(page, component_origin)
    other = page.context.new_page()
    typed(
        other,
        component_origin,
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    admin, button, posts = admin_page(page, component_origin)
    answered(admin, button)
    submit(other)
    eventually(admin, "() => window.heard.includes('sent')")
    admin.wait_for_timeout(SETTLED)
    button.click()
    visible(admin.locator("#open-form-ask"))
    assert posts == []


@pytest.mark.parametrize("missing", ["BroadcastChannel", "ParishConfirm"])
def test_open_form_still_opens_where_it_cannot_ask(page, component_origin, missing):
    """An old browser, or a page whose shared dialog script did not run."""
    typed(page, component_origin)
    if missing == "BroadcastChannel":
        page.context.add_init_script("delete window.BroadcastChannel")
        page.context.route(
            "**/open-form/",
            lambda route: route.fulfill(
                content_type="text/html", body="<p>Handed off</p>"
            ),
        )
        admin = page.context.new_page()
        admin.goto(component_origin + PLACES["directory"])
        assert admin.evaluate("!('BroadcastChannel' in window)")
        button = admin.locator("form[data-open-form] button").first
    else:
        admin, button, _ = admin_page(page, component_origin)
        answered(admin, button)
        admin.evaluate("window.ParishConfirm = undefined")
        assert admin.evaluate("!window.ParishConfirm")
    opens_unasked(admin, button)


@pytest.mark.parametrize("other", ["none", "untouched", "family"])
def test_it_opens_at_once_when_no_form_of_open_forms_has_unsent_answers(
    page, component_origin, other
):
    """As before: with no other tab, with a form nobody typed in, and beside a
    Family's own form, which is never asked about."""
    if other == "untouched":
        prepare(page, component_origin, assisted="named")
        expect(page.locator("[data-step-link]").first).to_be_attached()
    elif other == "family":
        typed(page, component_origin, assisted=False)
    admin, button, posts = admin_page(page, component_origin)
    button.hover()
    admin.wait_for_timeout(SETTLED)
    with page.context.expect_page() as opened:
        button.click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(admin.locator("#open-form-ask"))
    assert len(posts) == 1 and admin.evaluate("window.heard") == []


def test_it_asks_no_more_once_the_form_is_submitted_or_closed(page, component_origin):
    """The Admin page learns of a Submit by itself, and a closed tab no longer
    answers."""
    typed(
        page,
        component_origin,
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    admin, button, posts = admin_page(page, component_origin)
    answered(admin, button)
    submit(page)
    eventually(admin, "() => window.heard.includes('sent')")
    admin.wait_for_timeout(SETTLED)
    with page.context.expect_page() as opened:
        button.click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(admin.locator("#open-form-ask"))
    opened.value.close()

    typed(page, component_origin)
    answered(admin, button)
    page.close(run_before_unload=False)
    point_at(admin, button)
    admin.wait_for_timeout(SETTLED)
    with admin.context.expect_page() as opened:
        button.click()
    expect(opened.value.get_by_text("Handed off")).to_be_visible()
    hidden(admin.locator("#open-form-ask"))
    assert len(posts) == 2
