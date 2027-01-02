"""Preview this change in a browser (#2214 task 9): the button, and the panel
that reads itself (Sync UI spec, "Configuration form")."""

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync import scheduler
from parishkit.sync.jobs import panel, previews, queue
from parishkit.sync.jobs.models import PreviewResult, Run
from parishkit.sync.modules import storage

from ..planned_jobs import GROUPS
from ..runs_states import PROGRESS, FakeLoop
from .conftest import ENGINES, axe_violations, refill, visit, where
from .test_modules_browser import until

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("maintenance_flag"),
]
PAT = "pat@example.org"
RULE = {"group": "lectors@example.org", "enabled": True, "notify": "", "sources": []}
NOTIFY, BUTTON, LINE = '[name="cfg:notify"]', "#cf-preview", "#cf-preview-reason"
OURS, NEXT = "office@example.org", "#cf-preview-next"
SINCE = "You have changed the form since."
FINISHED, OTHER = "The Preview has finished.", "[data-cf-preview-other]"
# The words of the panel that run over.
OVER = """() => [...document.querySelectorAll(".cf-preview *")]
  .filter((each) => !each.closest("thead, .visually-hidden"))
  .filter((each) => each.clientWidth && each.scrollWidth > each.clientWidth + 1)
  .map((each) => each.textContent.trim().slice(0, 60))"""
# What stands above the panel, which nothing may move.
ABOVE = [NOTIFY, "#cf-save", BUTTON, ".cf-return", "#cf-status"]


def READS(response):
    """Whether this answers a read that the panel made by itself."""
    headers = response.request.headers
    return (
        headers.get("x-parishkit-region") == panel.REGION
        and headers.get("x-parishkit-read") == "passive"
    )


@pytest.fixture(autouse=True)
def loop(monkeypatch):
    """A scheduler that starts nothing, and every credential there."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    return loop


@pytest.fixture
def rule(page, app, planned):
    """A rule, whose page is open."""
    record = storage.add_record(GROUPS.module, "rules", RULE, actor=PAT)[1]
    visit(page, app.url(f"/modules/{GROUPS.module}/rules/{record}/"))
    return record


def end(changes=1):
    """Let the Preview under way end well, with so many additions."""
    result = PreviewResult.objects.get(run__ended_at=None)
    while step := queue.start_next(timezone.now(), 1):
        if step.module == result.module:
            step.counts = {"added": changes}
            step.save()
            result.changes = [
                ["Add", f"person-{n}@example.org", "In Lectors"] for n in range(changes)
            ]
            result.save()
        queue.finish(step, "succeeded", timezone.now())


LONG = (
    "Add a member and make them an owner of the group",
    "Maximiliana-Alexandrina Featherstonehaugh-Cholmondeley van den Berghe "
    "<maximiliana.alexandrina.featherstonehaugh-cholmondeley@parish-office.example.org>",
    "Leads the workgroup Extraordinary Ministers of Holy Communion for the Homebound",
)


def waiting(rule):
    """It is next in line."""


def running(rule):
    """Its own job is half way."""
    queue.finish(queue.start_next(timezone.now(), 1), "succeeded", timezone.now())
    step = queue.start_next(timezone.now(), 1)
    step.progress = PROGRESS | {
        "message": "Comparing the members of lectors@example.org",
        "done": 31,
        "total": 57,
        "unit": "members",
    }
    step.save()


def finished(rule):
    """Three pages, the first change a long one, more that were cut, errors, and
    a save since."""
    end(120)
    result = PreviewResult.objects.get()
    result.changes[0], result.dropped = LONG, 1200
    result.save()
    own = result.run.steps.get(module=result.module)
    own.counts, own.summary = {"added": 1320, "errors": 2}, "The group would be large."
    own.save()
    base = storage.record_base(GROUPS.module, rule)
    data = {**RULE, "enabled": False}
    storage.save_record(GROUPS.module, "rules", rule, data, actor=PAT, base=base)


def failed(rule):
    """Its data could not be had."""
    step = queue.start_next(timezone.now(), 1)
    queue.finish(step, "failed", timezone.now(), reason="ParishSoft gave no answer.")


def cancelled(rule):
    """By a person, in line."""
    queue.cancel(Run.objects.get(), PAT, timezone.now())


@pytest.mark.parametrize(
    "state", [waiting, running, finished, failed, cancelled], ids=lambda s: s.__name__
)
def test_each_state_passes_axe_and_fits(page, rule, axe_source, state):
    """At four widths, and in both schemes at the outer ones."""
    press(page)
    state(rule)
    page.reload()
    expect(page.locator("section.cf-preview")).to_be_visible()
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert page.evaluate(OVER) == []
        for scheme in ("light", "dark") if width in (1440, 320) else ():
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            assert axe_violations(page, axe_source) == []


def press(page):
    """Edit the rule and ask for a Preview."""
    page.locator(NOTIFY).fill(OURS)
    page.locator(BUTTON).click()
    expect(page.locator(LINE)).to_contain_text("Asked for.")


def test_a_press_keeps_the_edits_and_shows_how_it_goes(page, rule):
    """Nothing is saved, the focus stays on the button, which says why it is
    unavailable, and then how the Preview ended."""
    before = storage.newest(GROUPS.module).number
    press(page)
    button, line = page.locator(BUTTON), page.locator(LINE)
    expect(page.locator(NOTIFY)).to_have_value(OURS)
    expect(page.locator("section.cf-preview")).to_contain_text("Next in line")
    expect(button).to_be_focused()
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(line).to_contain_text("Your Preview of this module is under way")
    button.press("Enter")  # unavailable: it asks for none
    end()
    expect(line).to_have_text(f"{FINISHED} Adds\xa01.", timeout=15_000)
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(button).to_be_focused()
    assert storage.newest(GROUPS.module).number == before
    assert Run.objects.count() == 1
    # The edits are still there to save.
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    expect(page.locator("section.cf-preview")).to_contain_text("what is saved now")
    _, saved = storage.find(storage.newest(GROUPS.module).document, "rules", rule)
    assert saved["notify"] == OURS


def test_it_works_from_the_keyboard(page, rule):
    """Tab reaches Preview after Save, and Enter in a field saves, as ever."""
    page.locator(NOTIFY).fill(OURS)
    page.locator("#cf-save").focus()
    page.keyboard.press("Tab")
    expect(page.locator(BUTTON)).to_be_focused()
    page.keyboard.press("Space")
    expect(page.locator(LINE)).to_contain_text("Asked for.")
    page.locator(NOTIFY).press("Enter")
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert Run.objects.count() == 1


def test_its_reads_keep_what_the_person_is_at(page, rule):
    """An edit made while it runs stays, with the focus, and nothing above the
    panel moves as it starts, ends and is drawn again."""
    press(page)
    field, since = page.locator(NOTIFY), page.get_by_text(SINCE)
    expect(since).to_be_hidden()
    at = where(page, ABOVE)
    field.press("End")
    field.press_sequentially("x")
    expect(since).to_be_visible()
    queue.start_next(timezone.now(), 1)
    result = page.locator("section.cf-preview")
    expect(result).to_contain_text("ParishSoft download", timeout=15_000)
    expect(since).to_be_visible()
    queue.finish(Run.objects.get().steps.first(), "succeeded", timezone.now())
    end(3)
    expect(result).to_contain_text("Adds\xa03", timeout=15_000)
    expect(field).to_be_focused()
    expect(field).to_have_value(f"{OURS}x")
    expect(since).to_be_visible()
    assert where(page, ABOVE) == at
    field.press("Backspace")  # the form is again what it tried
    expect(since).to_be_hidden()


def test_an_edit_refilled_as_the_page_shows_is_noted(page, rule):
    """A field that the browser refills without an event on Back: the panel
    says that the form was changed since."""
    press(page)
    expect(page.get_by_text(SINCE)).to_be_hidden()
    refill(page, NOTIFY, "other@example.org")
    expect(page.get_by_text(SINCE)).to_be_visible()


def test_a_press_on_a_link_of_the_panel_is_not_lost(page, rule):
    """The panel waits with a new answer while a button is down on it."""
    press(page)
    cancel = page.get_by_role("button", name="Cancel run")
    cancel.scroll_into_view_if_needed()
    cancel.hover()
    page.mouse.down()
    with page.expect_response(READS, timeout=15_000):
        end()
    with page.expect_response(READS, timeout=15_000):
        pass
    expect(cancel).to_be_visible()
    page.mouse.up()
    expect(page.get_by_role("dialog")).to_be_visible()


def test_the_list_has_pages_and_stays_on_one(page, rule):
    """Also when the panel reads itself again, and the focus with it."""
    press(page)
    end(120)
    panel_ = page.locator("section.cf-preview")
    expect(panel_).to_contain_text("1–50 of 120", timeout=15_000)
    page.locator(NEXT).click()
    expect(panel_).to_contain_text("51–100 of 120")
    expect(page.locator(NEXT)).to_be_focused()
    with page.expect_response(READS, timeout=15_000):
        pass
    expect(panel_).to_contain_text("51–100 of 120")
    page.locator(NEXT).press("Enter")
    expect(panel_).to_contain_text("101–120 of 120")
    expect(page.locator(NEXT)).to_have_attribute("aria-disabled", "true")
    expect(page.locator(NOTIFY)).to_have_value(OURS)
    panel_.locator("summary").click()
    with page.expect_response(READS, timeout=65_000):
        pass
    expect(panel_.locator("table")).to_be_hidden()


def test_cancel_ends_it_in_the_panel(page, rule):
    """It asks first. The edits stay, and the focus goes to the heading."""
    press(page)
    page.get_by_role("button", name="Cancel run").click()
    page.get_by_role("dialog").get_by_role("button", name="Cancel run").click()
    expect(page.locator("section.cf-preview")).to_contain_text("was cancelled")
    expect(page.locator("#cf-preview-line")).to_contain_text("was cancelled.")
    expect(page.locator("#cf-preview-region-h")).to_be_focused()
    with page.expect_response(READS, timeout=15_000):
        pass
    expect(page.locator(LINE)).to_have_text("")  # it is said once
    expect(page.locator(BUTTON)).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator(NOTIFY)).to_have_value(OURS)


def test_a_cancel_that_goes_by_itself_leaves_the_focus_in_the_panel(page, rule):
    """The Preview ends while the person is on its button."""
    press(page)
    cancel = page.get_by_role("button", name="Cancel run")
    cancel.focus()
    end()
    expect(cancel).to_have_count(0, timeout=15_000)
    expect(page.locator("#cf-preview-region-h")).to_be_focused()


def test_cancel_asks_again_when_it_has_started(page, rule):
    """The answer brings its own question, in the panel."""
    press(page)
    page.get_by_role("button", name="Cancel run").click()
    queue.start_next(timezone.now(), 1)
    page.get_by_role("dialog").get_by_role("button", name="Cancel run").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("It has started meanwhile.")
    dialog.get_by_role("button", name="Keep running").click()
    expect(dialog).to_have_count(0)
    assert Run.objects.get().cancel_at is None


def save_by_another(rule, **fields):
    """Somebody else saves the rule so."""
    base = storage.record_base(GROUPS.module, rule)
    data = {**RULE, **fields}
    storage.save_record(GROUPS.module, "rules", rule, data, actor=PAT, base=base)


def ask_by_another(rule, **fields):
    """Somebody else asks for a Preview of the rule so."""
    base = storage.record_base(GROUPS.module, rule)
    edit = storage.edit_record(
        GROUPS.module, "rules", rule, {**RULE, **fields}, base=base
    )
    return previews.ask(storage.draft(edit), PAT, timezone.now())


def test_the_form_is_not_taken_for_what_another_tried(page, rule):
    """The panel says that it tried other settings: of somebody else's edits
    while one's own are in the form, and of one's own after a reload. Only
    one's own end is said on the button's line."""
    press(page)
    other, since = page.locator(OTHER), page.get_by_text(SINCE)
    result, line = page.locator("section.cf-preview"), page.locator(LINE)
    expect(other).to_be_hidden()
    end()
    expect(line).to_contain_text(FINISHED, timeout=15_000)
    expect(other).to_be_hidden()
    ask_by_another(rule, notify="records@example.org")
    expect(other).to_be_visible(timeout=65_000)
    expect(other).to_contain_text("other settings than this Preview tries.")
    expect(line).to_contain_text(f"{PAT}'s Preview")
    page.locator(NOTIFY).fill("more@example.org")
    expect(since).to_be_hidden()
    end(2)
    expect(result).to_contain_text("Adds\xa02", timeout=15_000)
    expect(other).to_contain_text("other settings than this Preview tried.")
    expect(line).to_have_text("")
    page.locator(NOTIFY).fill(OURS)
    page.locator(BUTTON).click()
    expect(result).to_contain_text("Next in line")
    expect(other).to_be_hidden()
    page.once("dialog", lambda dialog: dialog.accept())
    page.reload()
    expect(other).to_be_visible()


def test_a_preview_of_what_is_saved_fits_only_a_form_that_shows_it(page, rule):
    """One that was opened before the last save shows something else."""
    ask_by_another(rule)
    other, result = page.locator(OTHER), page.locator("section.cf-preview")
    expect(result).to_contain_text("It tries what is saved now", timeout=65_000)
    expect(other).to_be_hidden()
    queue.cancel(Run.objects.get(), PAT, timezone.now())
    expect(result).to_contain_text("was cancelled", timeout=15_000)
    save_by_another(rule, notify="records@example.org")
    ask_by_another(rule, notify="records@example.org")
    expect(result).to_contain_text("It tries what is saved now", timeout=65_000)
    expect(other).to_be_visible()


def test_one_of_another_page_has_a_link(page, app, rule):
    """To where it can be cancelled, for as long as it goes on."""
    visit(page, app.url(f"/modules/{GROUPS.module}/"))
    link, line = page.locator("#cf-preview-runs"), page.locator(LINE)
    expect(link).to_be_hidden()
    run = ask_by_another(rule)
    expect(link).to_be_visible(timeout=65_000)
    expect(line).to_contain_text("or cancel it on the Runs page.")
    queue.cancel(run, PAT, timezone.now())
    expect(link).to_be_hidden(timeout=65_000)
    expect(line).to_have_text("")


def test_a_page_that_is_left_keeps_no_names(page, rule):
    """The browser may keep the page as it is for Back. Then the panel reads
    itself again, and the page is where it was."""
    press(page)
    end(50)
    result = page.locator("section.cf-preview")
    expect(result).to_contain_text("person-0@example.org", timeout=15_000)
    page.locator("#cf-preview-run").scroll_into_view_if_needed()
    at = page.evaluate("window.scrollY")
    assert at > 1000
    page.evaluate(
        "() => window.dispatchEvent("
        "new PageTransitionEvent('pagehide', { persisted: true }))"
    )
    expect(result).to_have_text("")
    assert page.evaluate("window.scrollY") == at
    page.evaluate(
        "() => window.dispatchEvent("
        "new PageTransitionEvent('pageshow', { persisted: true }))"
    )
    expect(result).to_contain_text("person-0@example.org")
    assert page.evaluate("window.scrollY") == at
    expect(page.locator(NOTIFY)).to_have_value(OURS)


def test_an_answer_too_late_brings_no_names_back(page, rule):
    """A read that is out as the page is left is over. Its answer arrives all
    the same here, as its abort is kept from the browser, and doesn't fill the
    panel that was emptied. Back on the page, a new read does."""
    press(page)
    end(3)
    result = page.locator("section.cf-preview")
    expect(result).to_contain_text("person-0@example.org", timeout=15_000)
    page.evaluate(
        """() => {
          const fetch = window.fetch;
          window.fetch = (url, options) =>
            fetch(url, Object.assign({}, options, { signal: undefined }));
          window.turn = (state, leaving) => {
            Object.defineProperty(document, "visibilityState",
              { value: state, configurable: true });
            if (leaving) window.dispatchEvent(
              new PageTransitionEvent("pagehide", { persisted: true }));
            document.dispatchEvent(new Event("visibilitychange"));
          };
        }"""
    )
    held = []
    page.route("**/preview/?*", lambda route: held.append(route))
    until(page, lambda: held, 15_000)
    page.evaluate("window.turn('hidden', true)")
    expect(result).to_have_text("")
    # Read here and not from the page's response: the page never reads the
    # body of a dropped answer, so Playwright would wait for its end for ever.
    answer = held[0].fetch(timeout=5_000)
    assert "person-0@example.org" in answer.text()
    with page.expect_response(READS, timeout=5_000):
        held[0].fulfill(response=answer)
    page.wait_for_timeout(300)
    expect(result).to_have_text("")
    assert len(held) == 1
    page.evaluate("window.turn('visible', false)")
    until(page, lambda: len(held) == 2)
    held[1].continue_()
    expect(result).to_contain_text("person-0@example.org")


def test_an_ended_session_keeps_the_edits(page, app, context, rule):
    """And the line doesn't say to save, as that wasn't asked for."""
    page.locator(NOTIFY).fill(OURS)
    app.expire_session(context)
    page.locator(BUTTON).click()
    expect(page.locator(LINE)).to_contain_text("No Preview: your session ended.")
    expect(page.locator(LINE)).not_to_contain_text("Save")
    expect(page.locator(".session-notice")).to_be_visible()
    expect(page.locator(NOTIFY)).to_have_value(OURS)
    assert not Run.objects.exists()


def test_problems_get_the_focus_and_can_be_fixed(page, app, fake_module):
    """The summary speaks of a Preview, and the next press works."""
    visit(page, app.url(f"/modules/{fake_module.name}/"))
    retries = page.locator('[name="cfg:retries"]')
    retries.fill("99")
    page.locator(BUTTON).click()
    summary = page.locator(".error-summary")
    expect(summary).to_contain_text("Fix this problem to preview")
    expect(summary).to_be_focused()
    expect(page.locator(LINE)).to_contain_text("No Preview:")
    retries.fill("4")
    page.locator(BUTTON).click()
    expect(page.locator("section.cf-preview")).to_contain_text("Next in line")
    expect(retries).to_have_value("4")


def test_what_another_type_held_is_kept(page, app, fake_module):
    """Its fields aren't sent, and come back when it is chosen again."""
    visit(page, app.url(f"/modules/{fake_module.name}/"))
    kind = page.locator('[name="cfg:delivery.type"]')
    kind.select_option("folder")
    field = page.locator('[name="cfg:delivery.folder.address"]')
    field.fill("minutes")
    kind.select_option("")
    page.locator(BUTTON).click()
    expect(page.locator(LINE)).to_contain_text("Asked for.")
    kind.select_option("folder")
    expect(field).to_have_value("minutes")


def test_a_new_record_is_added_once(page, app, fake_module):
    """Its Preview goes with it to its own page, and Add a second time, from a
    page that went back to what it was, is refused."""
    address = app.url(f"/modules/{fake_module.name}/rules/new/")
    visit(page, address)
    page.locator('[name="cfg:group"]').fill("choir@example.org")
    page.locator(BUTTON).click()
    result = page.locator("section.cf-preview")
    expect(result).to_contain_text("Next in line")
    data = page.evaluate(
        "() => [...new FormData(document.querySelector('#cf-form')).entries()]"
    )
    end()
    expect(result).to_contain_text("Adds\xa01", timeout=15_000)
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Added as revision")
    expect(result).to_contain_text("what is saved now")
    assert page.url.endswith(f"/rules/{PreviewResult.objects.get().record}/")
    answer = page.evaluate(
        """async ([url, data]) => {
          const body = new FormData();
          data.forEach(([name, value]) => body.append(name, value));
          const headers = { "X-ParishKit-Inplace": "1" };
          const answer = await fetch(url, { method: "POST", body, headers });
          return [answer.status, (await answer.json()).message];
        }""",
        [address, data],
    )
    assert answer[0] == 409 and "added already" in answer[1]
    document = storage.newest(fake_module.name).document
    assert len(document["rules"]) == 1
