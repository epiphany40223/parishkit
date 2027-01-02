"""The Preview panel of a module's pages (Sync UI spec, "Configuration form";
#2214 task 9), against the planned modules."""

import re
from datetime import timedelta
from functools import partial

import pytest
from django.utils import timezone

from parishkit.sync import scheduler
from parishkit.sync.jobs import panel, previews, queue
from parishkit.sync.jobs import views as jobs_views
from parishkit.sync.jobs.models import PreviewDocument, PreviewResult, Run
from parishkit.sync.modules import storage
from parishkit.sync.modules import views as module_views

from .planned_jobs import DOWNLOAD, GROUPS, turn_on
from .revisions import rewrite_revision
from .runs_states import FakeLoop
from .test_modules_table import SCRIPT, body, words
from .test_modules_unions import sent

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
RULE = {"group": "lectors@example.org", "enabled": True, "notify": "", "sources": []}
PAT = "pat@example.org"


@pytest.fixture
def rule(monkeypatch):
    """A stored rule's id, with every credential there."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    return storage.add_record(GROUPS.module, "rules", RULE, actor=PAT)[1]


@pytest.fixture
def loop(monkeypatch):
    """A scheduler that starts nothing."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)
    return loop


@pytest.fixture
def url(rule):
    """The rule's page."""
    return f"/modules/{GROUPS.module}/rules/{rule}/"


def ask(rule, actor=PAT):
    """Ask for a Preview of an edit of that rule."""
    base = storage.record_base(GROUPS.module, rule)
    data = {**RULE, "notify": "office@example.org"}
    edit = storage.edit_record(GROUPS.module, "rules", rule, data, base=base)
    return previews.ask(storage.draft(edit), actor, timezone.now())


def finish(run, **counts):
    """Let it end well, with these counts."""
    now = run.queued_at
    queue.finish(queue.start_next(now, 1), "succeeded", now)
    own = queue.start_next(now + timedelta(seconds=1), 1)
    own.counts = counts
    own.save()
    queue.finish(own, "succeeded", now + timedelta(seconds=2))
    return PreviewResult.objects.get()


def test_the_page_shows_no_panel_before_the_first(signed_in, url):
    """And the button can be used."""
    html = signed_in.get(url).content.decode()
    assert 'id="cf-preview-region-h"' not in html
    button = re.search(r'<button[^>]*id="cf-preview"[^>]*>', html)[0]
    assert 'type="submit" name="preview"' in button and "aria-disabled" not in button


def test_the_page_shows_it_in_line_and_then_what_it_would_do(signed_in, rule, url):
    """What a module says is escaped."""
    run = ask(rule)
    html = signed_in.get(url).content.decode()
    assert "Next in line" in html and "is under way" in html
    result = finish(run, added=1, unchanged=3)
    result.changes = [["Add", "<script>alert(1)</script>", "So it is"]]
    result.save()
    html = signed_in.get(url).content.decode()
    assert "Adds\xa01, 3\xa0unchanged" in html and "A Preview saves nothing." in html
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html


@pytest.mark.parametrize(
    "counts, listed, words",
    [
        (
            {"added": 14, "removed": 2, "unchanged": 41},
            16,
            "Adds 14, removes 2, 41 unchanged",
        ),
        ({"updated": 6200}, 6200, "Changes 6,200"),
        ({}, 1, "Makes 1 change"),
        ({}, 0, "This would change nothing"),
        ({"unchanged": 41}, 0, "This would change nothing"),
    ],
)
def test_the_headline_says_what_it_would_do(counts, listed, words):
    """By what the job counted, or else by its list."""
    said = panel.headline(counts, listed)
    assert said.replace("\N{NO-BREAK SPACE}", " ") == words
    # No number stands at the start of a line, apart from its word.
    assert not any(
        part[:1].isdigit() for part in said.split(" ")[1:] if "\xa0" not in part
    )


OTHER = re.compile(r"data-cf-preview-other( hidden)?>")
KEPT = "no-store"


def test_no_browser_keeps_a_page_with_a_preview_in_it(signed_in, rule, url, loop):
    """It names people, so Back must not show it a day later, or to somebody
    else. Every other page can be kept."""

    def kept(answer):
        """Whether a browser may keep it."""
        return KEPT not in answer.get("Cache-Control", "")

    module = f"/modules/{GROUPS.module}/"
    region = {**SCRIPT, "X-ParishKit-Region": "history-region"}
    pages = (url, module, f"{module}rules/new/")
    assert all(kept(signed_in.get(each)) for each in pages)
    for page in (url, module):
        assert not kept(tell(signed_in, page))
        finish(Run.objects.get(ended_at=None), added=1)
        assert not kept(signed_in.get(page))
        assert kept(signed_in.get(page, headers=region))
        PreviewResult.objects.all().delete()
        assert kept(signed_in.get(page))


def test_no_browser_keeps_the_other_answers_with_a_preview(signed_in, rule, loop):
    """The panel's own, Cancel's, the Runs page, Past runs and the run's page."""
    run = ask(rule)
    panel_ = f"/modules/{GROUPS.module}/preview/?record={rule}"
    for page in (panel_, "/runs/", "/"):
        answer = signed_in.get(page)
        assert answer.status_code == 200, page
        assert KEPT in answer["Cache-Control"], page
    for region in ({}, {**SCRIPT, "X-ParishKit-Region": panel.REGION}):
        answer = signed_in.post(
            f"/runs/{run.pk}/cancel/", {"started": "no"}, headers=region
        )
        assert answer.status_code == 200 and KEPT in answer["Cache-Control"]
    turn_on(DOWNLOAD, GROUPS)
    for press in ("run", "turn-on"):
        answer = signed_in.post(f"/runs/{GROUPS.module}/{GROUPS.job}/{press}/")
        assert answer.status_code == 200 and KEPT in answer["Cache-Control"]
    for page in ("/runs/past/", f"/runs/{run.pk}/"):
        answer = signed_in.get(page)
        assert answer.status_code == 200 and KEPT in answer["Cache-Control"]


def test_a_page_says_when_its_form_is_not_what_was_tried(signed_in, rule, url, loop):
    """To another administrator, or after a reload, the form shows what is
    saved, and not the edits that the Preview tried."""
    pressed = body(tell(signed_in, url, notify="office@example.org"))
    assert OTHER.findall(pressed) == [" hidden"]
    html = signed_in.get(url).content.decode()
    assert (
        OTHER.findall(html) == [""]
        and "other settings than this Preview tries." in html
    )
    finish(Run.objects.get(), added=1)
    html = signed_in.get(url).content.decode()
    assert (
        OTHER.findall(html) == [""]
        and "other settings than this Preview tried." in html
    )
    assert html.index("than this Preview tried") < html.index("A Preview saves nothing")
    saved = sent(pressed)
    html = body(signed_in.post(url, saved, follow=True))
    assert OTHER.findall(html) == [" hidden"]
    assert "It tried what is saved now." in html


def test_a_refused_save_is_not_what_was_tried(
    signed_in, loop, fake_module, monkeypatch
):
    """A Preview of what is saved is in the panel, and not of these edits."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    page = f"/modules/{fake_module.name}/"
    html = body(tell(signed_in, page))
    assert OTHER.findall(html) == [" hidden"] and " data-saved=" in html
    answer = signed_in.post(page, sent(html, retries="99"))
    assert answer.status_code == 400 and OTHER.findall(body(answer)) == [""]


def test_a_form_of_older_settings_is_not_what_was_tried(signed_in, rule, url, loop):
    """A Preview of what is saved now, on a page that was opened before that."""
    old = sent(body(signed_in.get(url)))
    base = storage.record_base(GROUPS.module, rule)
    now = {**RULE, "notify": "records@example.org"}
    storage.save_record(GROUPS.module, "rules", rule, now, actor=PAT, base=base)
    fresh = body(tell(signed_in, url))
    base = storage.record_base(GROUPS.module, rule)
    assert f'data-saved="{base}"' in fresh and "It tries what is saved now" in fresh
    answer = signed_in.post(
        url, old, headers={**SCRIPT, "X-ParishKit-Region": "cf-region"}
    )
    assert answer.status_code == 409 and OTHER.findall(body(answer)) == [""]


def test_out_of_date_is_said_once_the_settings_have_changed(signed_in, rule, url):
    """Of the record, or of the module's own, but not of another record."""
    finish(ask(rule), added=1)
    words_ = "The saved settings have changed since."
    html = signed_in.get(url).content.decode()
    assert ">Finished" in html and words_ not in html and "Out of date" not in html
    storage.add_record(
        GROUPS.module, "rules", {**RULE, "group": "choir@example.org"}, actor=PAT
    )
    assert words_ not in signed_in.get(url).content.decode()
    module = storage.module_base(GROUPS.module)
    storage.save(GROUPS.module, {"leader_roles": ["Chair"]}, actor=PAT, base=module)
    html = signed_in.get(url).content.decode()
    assert "Out of date" in html and words_ in html and ">Finished" not in html


def test_out_of_date_follows_the_record_itself(signed_in, rule, url, loop):
    """A save of it, and not one that put back what the Preview tried."""
    tell(signed_in, url)
    finish(Run.objects.get(), added=1)
    for notify, badge in (("a@example.org", "Out of date"), ("", "Finished")):
        base = storage.record_base(GROUPS.module, rule)
        data = {**RULE, "notify": notify}
        storage.save_record(GROUPS.module, "rules", rule, data, actor=PAT, base=base)
        html = signed_in.get(url).content.decode()
        assert f"</svg>{badge}</span>" in html, badge
        assert ("It tried what is saved now." in html) == (badge == "Finished")


def test_out_of_date_follows_the_module_on_its_own_page(signed_in, rule, loop):
    """Any save of it, as its Preview tries every rule. The form's token there
    is that of the module's own settings, and not the newest revision's."""
    page = f"/modules/{GROUPS.module}/"
    html = body(tell(signed_in, page))
    base = storage.module_base(GROUPS.module)
    assert base != storage.newest(GROUPS.module).number
    assert f' data-saved="{base}"' in html
    finish(Run.objects.get(), added=1)
    assert "Out of date" not in signed_in.get(page).content.decode()
    more = {**RULE, "group": "choir@example.org"}
    storage.add_record(GROUPS.module, "rules", more, actor=PAT)
    assert "</svg>Out of date</span>" in signed_in.get(page).content.decode()


def test_one_that_failed_says_so(signed_in, rule, url):
    """In words and by its kind, with whether the form is what it tried. One
    that was cancelled needs none of that."""
    run = ask(rule, "admin@example.org")
    step = queue.start_next(run.queued_at, 1)
    queue.finish(step, "failed", timezone.now(), reason="ParishSoft gave no answer.")
    html = body(signed_in.get(url))
    assert "The Preview couldn't finish</p>" in html
    assert 'data-said="The Preview couldn\'t finish." data-kind="error"' in html
    assert "ParishSoft download: ParishSoft gave no answer." in html
    assert OTHER.findall(html) == [""]
    queue.cancel(ask(rule, "admin@example.org"), PAT, timezone.now())
    html = body(signed_in.get(url))
    assert 'data-said="The Preview was cancelled." data-kind=""' in html
    assert "The Preview was cancelled</p>" in html and OTHER.findall(html) == []


def test_damaged_settings_keep_the_panel(signed_in, rule, loop):
    """The page has no form then to tell the Preview from."""
    page = f"/modules/{GROUPS.module}/"
    tell(signed_in, page)
    revision = storage.newest(GROUPS.module)
    revision.document["rules"] = "none"
    rewrite_revision(revision)
    answer = signed_in.get(page)
    html = body(answer)
    assert answer.status_code == 200 and 'id="cf-form"' not in html
    assert "Next in line" in html and OTHER.findall(html) == [" hidden"]


def test_a_form_fits_only_the_run_that_tries_it():
    """Or what is saved, when the Preview tries that."""
    fits = module_views.shows_what_it_tries
    shown = {"each": {"run": Run(pk=7)}, "saved": False}
    assert fits({"tried": 7, "refused": True}, shown)
    assert not fits({"tried": 6, "refused": True}, shown)
    assert not fits({"tried": None, "refused": False}, shown)
    assert fits({"tried": None, "refused": False}, shown | {"saved": True})


def test_the_whole_panel_of_one_that_finished(signed_in, rule, url):
    """Its job's own words, its list, open, and for how long it is shown."""
    result = finish(ask(rule))
    html = signed_in.get(url).content.decode()
    assert "<details" not in html.split('id="cf-preview-region-h"')[1]
    assert "This would change nothing</p>" in html
    result.changes, result.dropped = [["Add", "a", ""], ["Add", "b", ""]], 1200
    result.save()
    own = result.run.steps.get(module=GROUPS.module)
    own.summary = "The group would have 55 members."
    own.save()
    html = signed_in.get(url).content.decode()
    assert "Makes\xa01,202 changes</p>" in html
    assert "The group would have 55 members.</p>" in html
    assert '<details class="cf-preview-list" open>' in html
    assert "Shown for a day." in html
    assert "data-cf-preview-since hidden>" in html


def test_the_button_keeps_what_else_is_in_the_way(signed_in, rule, url, monkeypatch):
    """The credential that is missing, for when the Preview under way has
    ended, and a locked form's own reason, without a link to Runs."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "No key.")
    html = signed_in.get(url).content.decode()
    assert 'data-lacking="No key." data-reason-prerequisite="No key."' in html
    ask_ = previews.refusal
    monkeypatch.setattr(previews, "refusal", lambda *_: None)
    run = ask(rule)
    monkeypatch.setattr(previews, "refusal", ask_)
    html = signed_in.get(url).content.decode()
    assert 'data-lacking="No key." data-reason-prerequisite="Your' not in html
    assert f'data-lacking="No key." data-reason-prerequisite="{PAT}' in html
    monkeypatch.setattr(module_views, "lock_reason", lambda _: "Locked.")
    html = signed_in.get(f"/modules/{GROUPS.module}/").content.decode()
    assert f"(run {run.pk})" in html  # it is under way, elsewhere
    assert 'data-reason-prerequisite="Locked." aria-disabled="true"' in html
    assert re.search(r'id="cf-preview-runs"[^>]* hidden>', html)


def test_a_list_that_was_cut_says_so(signed_in, rule, url):
    """And how many errors there were on the way."""
    run = ask(rule)
    result = finish(run, added=1202, errors=2)
    result.changes, result.dropped = [["Add", "a", ""], ["Add", "b", ""]], 1200
    result.save()
    html = signed_in.get(url).content.decode()
    assert "</svg>The first 2 changes</summary>" in html
    assert "1,200 more changes not shown." in html
    assert "2 errors on the way." in html
    assert f'href="/logs/?run={run.pk}&amp;range=all"' in html
    result.dropped = 0
    result.save()
    html = signed_in.get(url).content.decode()
    assert "</svg>The 2 changes</summary>" in html and "not shown" not in html


def test_one_that_was_cancelled_in_line_says_only_that(signed_in, rule, url):
    """Not that its download never started."""
    run = ask(rule)
    queue.cancel(run, PAT, run.queued_at)
    html = signed_in.get(url).content.decode()
    assert "The Preview was cancelled" in html and "Not started." not in html


def test_one_that_a_restart_ended_says_what_was_cut_off(signed_in, rule, url):
    """The download's reason, and not that its own job never started."""
    run = ask(rule)
    queue.start_next(run.queued_at, 1)
    queue.settle(run.queued_at)
    html = signed_in.get(url).content.decode()
    assert f"ParishSoft download: {queue.PREVIEW_LEFT}" in html
    assert "Not started." not in html


# ---- The button -------------------------------------------------------------


def tell(client, url, press="cf-region", **changes):
    """Press Preview on a page with these changes of its form."""
    data = sent(body(client.get(url)), **changes) | {"preview": "1"}
    return client.post(url, data, headers={**SCRIPT, "X-ParishKit-Region": press})


def test_preview_tries_what_the_form_shows_and_saves_nothing(
    signed_in, rule, url, loop
):
    """The answer is the form as it was sent, still not saved, and the panel."""
    before = storage.newest(GROUPS.module).number
    answer = tell(signed_in, url, notify="office@example.org")
    html, run = body(answer), Run.objects.get()
    assert answer.status_code == 200 and answer["X-ParishKit-Region"] == "cf-region"
    assert words(answer) == "Asked for."
    assert f'data-refused data-tried="{run.pk}"' in html
    assert 'value="office@example.org"' in html and "Next in line" in html
    assert f'data-busy="Your Preview of this module is under way (run {run.pk})' in html
    assert re.search(r'id="cf-preview"[^>]* aria-disabled="true"', html)
    assert (storage.newest(GROUPS.module).number, loop.woken) == (before, 1)
    tried = PreviewDocument.objects.get()
    assert tried.document["rules"][0]["notify"] == "office@example.org"
    assert (run.actor, tried.record) == ("admin@example.org", rule)


def test_a_preview_of_what_is_saved_leaves_no_edits_to_save(signed_in, url, loop):
    """Leaving the page then asks nothing."""
    html = body(tell(signed_in, url))
    assert " data-tried=" in html and " data-refused" not in html


def test_the_modules_own_settings_can_be_previewed(signed_in, rule, loop):
    """Of no record, and its panel is on the module's page."""
    page = f"/modules/{GROUPS.module}/"
    html = body(tell(signed_in, page, leader_roles="Leader\nChair"))
    tried = PreviewDocument.objects.get()
    assert tried.record == "" and tried.document["leader_roles"] == ["Leader", "Chair"]
    assert (
        "Next in line" in html
        and 'data-address="/modules/google-groups/preview/?record=&amp;page=1"' in html
    )


def test_a_new_record_is_previewed_and_added_under_one_id(
    signed_in, loop, fake_module, monkeypatch
):
    """The id is the page's: a second Preview replaces the first, and after
    Add the panel is on the record's page."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    add = f"/modules/{fake_module.name}/rules/new/"
    html = body(tell(signed_in, add, group="choir@example.org"))
    record = PreviewResult.objects.get().record
    assert f'name="new_id" value="{record}"' in html and " data-refused" in html
    assert f"?record={record}&amp;page=1" in html and "Next in line" in html
    end_all()
    data = sent(html)
    head = {**SCRIPT, "X-ParishKit-Region": "cf-region"}
    signed_in.post(add, data | {"preview": "1"}, headers=head)
    assert PreviewResult.objects.get().record == record
    end_all()
    added = signed_in.post(add, data, headers=head)
    html = body(added)
    assert "Added as revision" in words(added)
    assert f"/rules/{record}/" in html and "It tried what is saved now" in html
    again = signed_in.post(add, data, headers=head)
    assert again.status_code == 409 and "added already" in again.json()["message"]


def test_a_copy_of_a_record_that_changed_since_is_not_previewed(
    signed_in, loop, fake_module, monkeypatch
):
    """As Add refuses it: the page shows what was copied then."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    name, rule = fake_module.name, {"group": "choir@example.org"}
    source = storage.add_record(name, "rules", rule, actor=PAT)[1]
    add = f"/modules/{name}/rules/new/?from={source}"
    data = sent(body(signed_in.get(add)), group="lectors@example.org")
    data |= {"preview": "1"}
    base = storage.record_base(name, source)
    now = {"group": "cantors@example.org"}
    storage.save_record(name, "rules", source, now, actor=PAT, base=base)
    headers = {**SCRIPT, "X-ParishKit-Region": "cf-region"}
    answer = signed_in.post(add, data, headers=headers)
    assert answer.status_code == 409 and not Run.objects.exists()
    assert answer.json()["message"].startswith("No Preview:")


def end_all():
    """Let every step that waits end well."""
    while step := queue.start_next(timezone.now(), 1):
        queue.finish(step, "succeeded", timezone.now())


def test_an_id_that_sync_did_not_make_is_not_used(signed_in, rule, loop):
    """A page's id is 32 digits; anything else gets a new one."""
    for id_ in ("", "../x", "G" * 32, "a" * 33):
        made = module_views.new_id_of({"new_id": id_})
        assert made != id_ and re.fullmatch("[0-9a-f]{32}", made)
    assert module_views.new_id_of({"new_id": "a" * 32}) == "a" * 32


@pytest.mark.parametrize("page", ["", "rules/new/", "rules/{}/"])
def test_problems_are_marked_in_words_for_a_preview(
    signed_in, loop, fake_module, monkeypatch, page
):
    """As a save marks them, and nothing is queued."""
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    name, rule = fake_module.name, {"group": "choir@example.org"}
    record = storage.add_record(name, "rules", rule, actor=PAT)[1]
    wrong = {"retries": "99"} if not page else {"group": ""}
    answer = tell(signed_in, f"/modules/{name}/{page.format(record)}", **wrong)
    html = body(answer)
    assert answer.status_code == 400 and not Run.objects.exists()
    assert words(answer) == module_views.NO_PREVIEW
    assert "Fix this problem to preview" in html and 'aria-invalid="true"' in html


def test_a_preview_of_an_old_page_is_refused(signed_in, rule, url, loop):
    """It names who saved since, and both buttons need a reload."""
    data = sent(body(signed_in.get(url))) | {"preview": "1"}
    base = storage.record_base(GROUPS.module, rule)
    now = {**RULE, "notify": "records@example.org"}
    storage.save_record(GROUPS.module, "rules", rule, now, actor=PAT, base=base)
    head = {**SCRIPT, "X-ParishKit-Region": "cf-region"}
    answer = signed_in.post(url, data, headers=head)
    html = body(answer)
    assert answer.status_code == 409 and not Run.objects.exists()
    assert words(answer) == "No Preview: this page is out of date."
    assert "Reload the page to preview again." in html and PAT in html


def test_a_press_is_refused_in_words(signed_in, rule, url, loop, monkeypatch, settings):
    """Another's Preview is under way, the settings are too large, there is no
    scheduler, or an update installs: the line says so, and nothing is queued."""
    ask(rule)
    for words_, status in (
        (f"{PAT}'s Preview of this module is under way", 409),
        (previews.TOO_LARGE, 409),
        (jobs_views.NOT_HERE, 409),
        ("update", 503),
    ):
        answer = tell(signed_in, url)
        assert answer.status_code == status
        assert words_ in answer.json()["message"]
        assert Run.objects.count() == 1
        if words_ == previews.TOO_LARGE:
            monkeypatch.setattr(scheduler, "_loop", None)
        elif words_ == jobs_views.NOT_HERE:
            settings.SYNC_MAINTENANCE_FILE.touch()
        else:
            monkeypatch.setattr(previews, "PREVIEW_DOCUMENT_BYTES", 10)


# ---- The panel's own reads --------------------------------------------------


def read(client, rule, **query):
    """The panel, as it reads itself."""
    headers = {"X-ParishKit-Region": panel.REGION, "X-ParishKit-Read": "passive"}
    url = f"/modules/{GROUPS.module}/preview/"
    return client.get(url, {"record": rule, **query}, headers=headers)


def test_the_panel_reads_itself_and_opens_no_credential(
    signed_in, rule, url, monkeypatch
):
    """Nothing in an answer differs each time, or it would be drawn again."""

    def never(*args):
        """No slot is asked for."""
        raise AssertionError("a credential was opened")

    assert b"data-cf-preview-state" in read(signed_in, rule).content
    run = ask(rule, "admin@example.org")
    monkeypatch.setattr(previews, "missing_credential", never)
    first, second = read(signed_in, rule), read(signed_in, rule)
    assert first["X-ParishKit-Region"] == panel.REGION
    strip = partial(re.sub, r'name="csrfmiddlewaretoken" value="[^"]+"', "")
    assert strip(body(first)) == strip(body(second))
    assert "data-said" not in body(first) and "data-saved" not in body(first)
    assert f' data-run="{run.pk}"' in body(first)
    finish(run, added=14, unchanged=3)
    html = body(read(signed_in, rule))
    assert 'data-busy=""' in html
    assert 'data-said="The Preview has finished. Adds\xa014, 3\xa0unchanged."' in html
    assert signed_in.get("/modules/no-such/preview/").status_code == 404


def test_the_list_has_pages_and_the_panel_stays_on_one(signed_in, rule):
    """50 changes each, and a page past the end is the last one."""
    result = finish(ask(rule), added=120)
    result.changes = [["Add", f"person-{n}@example.org", ""] for n in range(120)]
    result.save()
    for page, first, last, buttons, shown in (
        (1, 1, 50, 1, 1),
        (2, 51, 100, 2, 2),
        (3, 101, 120, 1, 3),
        (9, 101, 120, 1, 3),
        ("x", 1, 50, 1, 1),
    ):
        html = body(read(signed_in, rule, page=page))
        assert f"{first}–{last} of 120" in html
        assert f"person-{first - 1}@" in html and f"person-{last}@" not in html
        assert html.count('type="submit" form="cf-preview-nav"') == buttons
        assert f"record={rule}&amp;page={shown}" in html


def test_cancel_answers_with_the_panel(signed_in, rule, loop):
    """One in line ends at once, and the heading has the focus."""
    run = ask(rule)
    headers = {**SCRIPT, "X-ParishKit-Region": panel.REGION}
    answer = signed_in.post(
        f"/runs/{run.pk}/cancel/", {"started": "no"}, headers=headers
    )
    html = body(answer)
    assert words(answer) == f"Run {run.pk} was cancelled."
    assert answer["X-ParishKit-Region"] == panel.REGION
    assert "The Preview was cancelled" in html and "data-inplace-focus" in html
    assert " data-answered" in html  # so the button's line doesn't say it too
    assert " data-answered" not in body(read(signed_in, rule))


def test_only_who_asked_is_told_of_the_end(signed_in, rule, url, loop):
    """The button's line says it, and somebody else's is not this person's."""
    ask(rule)
    end_all()
    assert "data-said" not in body(read(signed_in, rule))
    tell(signed_in, url)
    end_all()
    assert 'data-said="The Preview has finished.' in body(read(signed_in, rule))


@pytest.mark.parametrize("started", [False, True])
def test_cancel_asks_in_words_of_a_preview(signed_in, rule, url, started):
    """It changes nothing, so nothing that it changed stays changed."""
    run = ask(rule)
    if started:
        queue.start_next(run.queued_at, 1)
    for page in (url, "/runs/"):
        html = signed_in.get(page).content.decode()
        assert "A Preview changes nothing, so there is nothing to undo." in html
        assert ("It is stopped where it is." in html) == started
        assert "stays changed" not in html and "has been changed" not in html


def test_one_of_another_page_is_found_on_the_runs_page(signed_in, rule, url, loop):
    """Its own page has the panel to cancel it in, and this one a link."""
    link = re.compile(r'<a [^>]*id="cf-preview-runs" href="/runs/"[^>]*?( hidden)?>')
    run = ask(rule)
    here = signed_in.get(url).content.decode()
    assert link.findall(here) == [" hidden"] and " data-elsewhere" not in here
    assert "Wait for it, or cancel it." in here
    module = f"/modules/{GROUPS.module}/"
    there = signed_in.get(module).content.decode()
    assert link.findall(there) == [""] and " data-elsewhere" in there
    assert "Wait for it, or cancel it on the Runs page." in there
    assert tell(signed_in, url).json()["message"].endswith(", or cancel it.")
    refused = tell(signed_in, module).json()["message"]
    assert refused.endswith(
        f"(run {run.pk}). Wait for it, or cancel it on the Runs page."
    )


def test_cancel_asks_again_about_one_that_has_started(signed_in, rule, loop):
    """With the words that are true now, in the panel."""
    run = ask(rule)
    queue.start_next(run.queued_at, 1)
    headers = {**SCRIPT, "X-ParishKit-Region": panel.REGION}
    answer = signed_in.post(
        f"/runs/{run.pk}/cancel/", {"started": "no"}, headers=headers
    )
    html = body(answer)
    assert answer.status_code == 409 and "It has started meanwhile." in html
    assert (
        f'id="cf-preview-again-dialog-{run.pk}"' in html and "data-dialog-show" in html
    )
    assert 'data-opened-by="cf-preview-region-h"' in html


def test_cancel_of_another_run_never_answers_with_a_panel(signed_in, loop):
    """Only a Preview has one."""
    turn_on(DOWNLOAD, GROUPS)
    run = queue.run_now(GROUPS, PAT, timezone.now())
    headers = {**SCRIPT, "X-ParishKit-Region": panel.REGION}
    answer = signed_in.post(
        f"/runs/{run.pk}/cancel/", {"started": "no"}, headers=headers
    )
    assert "X-ParishKit-Region" not in answer
