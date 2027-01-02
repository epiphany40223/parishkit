"""The hooks later issues fill in (#2216 tasks 4.1 to 4.4), against made-up
modules shaped like the real ones (``fake_module.planned``).

The tests under "Placeholders" pin what each hook does until its issue
replaces it (#2217 the pickers, #2214 the job runner): that issue
changes what the test names, and the test with it. All that each must
change is listed in references.py and in the jobs spec (Preview runs).
The other tests hold whatever the hooks answer, which they set themselves.
"""

import re
from datetime import UTC, datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.sync.modules import (
    checks,
    forms,
    references,
    registry,
    runs,
    schema,
    storage,
)
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import slots

from .fake_module.planned import PATHS
from .revisions import rewrite_revision
from .test_modules_table import SCRIPT, body, names, words
from .test_modules_unions import Form, sent
from .test_slots import api_key

ADMIN = "admin@example.org"
GROUPS = "google-groups"
PAGE = f"/modules/{GROUPS}/"
SOURCES = [
    {"type": "ministries", "ministries": [4417, 12]},
    {"type": "workgroup", "base": None, "leaders": [88]},
]
MINISTRY = Use("ps_ministry", 4417)
LEADERS = Use("ps_member_workgroup", 88)
# As a page shows it, never as "deleted", which Sync can't know.
MISSING = "No longer found in ParishSoft, or no longer shared with Sync's account:"
# When the services were asked, where a test says itself what is missing.
CHECKED = datetime(2026, 12, 31, 17, 5, tzinfo=UTC)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = PATHS


def add(module, collection, **fields):
    """Add a record as another administrator; return its id."""
    return storage.add_record(module, collection, fields, actor="b@example.org")[1]


def rule(group="01abc", **fields):
    """Add a Google Groups rule."""
    return add(GROUPS, "rules", group=group, **fields)


def stored(record_id, collection="rules", module=GROUPS):
    """A record as the newest revision stores it."""
    return storage.find(storage.newest(module).document, collection, record_id)[1]


def address(record_id):
    """A rule's page."""
    return f"{PAGE}rules/{record_id}/"


def gone(monkeypatch, *missing):
    """Have ``references.broken`` answer, of the uses asked about, those
    ``missing``. Returns the questions asked."""
    asked = []

    def broken(uses, kinds=()):
        """Note the question and answer it."""
        asked.append(set(uses))
        return references.Checked(frozenset(missing) & asked[-1], as_of=CHECKED)

    monkeypatch.setattr(references, "broken", broken)
    return asked


def called(monkeypatch, known):
    """Have ``references.names`` answer the names ``known`` of the uses asked
    about. Returns the questions asked."""
    asked = []

    def current(uses):
        """Note the question and answer it."""
        asked.append(set(uses))
        return {use: known[use] for use in uses if use in known}

    monkeypatch.setattr(references, "names", current)
    return asked


# ---- Placeholders ----------------------------------------------------------


def chips(html):
    """The names of the references that a page's lists hold."""
    return set(re.findall(r"data-chip-name>([^<]+)<", html))


def test_placeholder_a_reference_is_shown_but_not_changed(signed_in):
    """#2217 replaces ``field_reference.html`` with its pickers: until then
    each reference shows what is stored, and Change says why it can't."""
    html = body(signed_in.get(address(rule(sources=SOURCES))))
    changes = re.findall(r'<button[^>]* id="([^"]+-change)"([^>]*)>', html)
    # The group's, and each source's (a type not chosen, and the blank item
    # Add copies, are drawn too): ministries, a base and the leaders.
    assert len(changes) == 1 + 3 * 3
    for name, rest in changes:
        assert 'aria-disabled="true" data-unavailable="prerequisite"' in rest
        reason = name.removesuffix("-change") + "-note-reason"
        assert f'aria-describedby="{reason}"' in rest
        assert f'id="{reason}" data-line-part="reason">{references.PICKERS}<' in html
    for shown in ("Google Group 01abc", "None yet"):
        assert f">{shown}</p>" in html
    assert chips(html) == {"Ministry 4417", "Ministry 12", "Member workgroup 88"}
    assert html.count(" data-picker-remove>") == 1  # the one in page.html
    form = Form(html)
    assert len(form.ids) == len(set(form.ids))
    sends = {name for name, _ in form.pairs if name.startswith("cfg:")}
    assert "cfg:notify" in sends
    assert not any(re.search("group$|ministries$|base$|leaders$", n) for n in sends)


def test_a_reference_has_its_template_whatever_the_reason(monkeypatch):
    """The field's kind chooses it, not the words of its note, so #2217 can
    drop or change the reason and still draw its picker there."""
    monkeypatch.setattr(references, "PICKERS", "")
    item = registry.tree("constant-contact").child("mappings").item
    drawn = {field.path: field.template for field in forms.fields(item, {})}
    assert drawn["workgroup"] == drawn["target"] == "sync/modules/field_reference.html"
    assert drawn["notify"] == "sync/modules/field_text.html"


def test_a_preview_says_which_credential_it_lacks(signed_in):
    """Beside its button, which is unavailable for that."""
    for page in (PAGE, address(rule())):
        html = body(signed_in.get(page))
        assert re.search(r'id="cf-preview"[^>]* aria-disabled="true"', html)
        assert "ParishSoft download has no credential that it can use" in html


def test_placeholder_the_schedule_tab_runs_nothing(signed_in):
    """#2214 replaces ``schedule.html``: each job, and why none runs."""
    html = body(signed_in.get(f"{PAGE}?tab=schedule"))
    assert re.search(r'id="tab-schedule" aria-selected="true"', html)
    assert re.search(r'id="panel-schedule" aria-labelledby="tab-schedule">', html)
    assert re.search(r'id="panel-settings" aria-labelledby="tab-settings" hidden', html)
    assert 'data-url="/modules/google-groups/?tab=schedule"' in html
    button = re.search(r'<button[^>]*id="cf-run-sync"[^>]*>', html)[0]
    assert 'aria-disabled="true" data-unavailable="prerequisite"' in button
    assert 'aria-describedby="cf-runs-reason"' in button
    assert f'id="cf-runs-reason" data-line-part="reason">{runs.RUNS}<' in html


def test_only_a_modules_page_has_the_schedule_tab(signed_in):
    """A record's page reads the address's tab as Settings."""
    html = body(signed_in.get(f"{address(rule())}?tab=schedule"))
    assert "tab-schedule" not in html
    assert re.search(r'id="tab-settings" aria-selected="true"', html)


def test_the_schedule_tab_lists_every_job_in_the_manifests_order(signed_in):
    """Two jobs, each with its own Run now; Preview runs the first."""
    html = body(signed_in.get("/modules/constant-contact/?tab=schedule"))
    assert re.findall(r'id="cf-run-([a-z-]+)"', html) == [
        "sync",
        "unsubscribed-report",
    ]


def test_the_schedule_tab_says_when_a_producer_runs(signed_in):
    """It has no schedule; a job that has one says nothing of the kind."""
    words = '<span class="cf-row-sub">Runs when another job needs its data</span>'
    html = body(signed_in.get("/modules/parishsoft/?tab=schedule"))
    assert html.count(words) == 1 and 'id="cf-run-sync"' in html
    assert words not in body(signed_in.get(f"{PAGE}?tab=schedule"))


# ---- The planned modules ------------------------------------------------------


def test_the_planned_modules_register_together():
    """Each can declare its references, datasets, jobs and slots."""
    assert [m.name for m in registry.all()] == [
        "parishsoft",
        "google-groups",
        "rosters",
        "calendars",
        "constant-contact",
    ]
    kinds = {
        m.name: schema.reference_kinds(registry.tree(m.name)) for m in registry.all()
    }
    assert kinds == {
        "parishsoft": set(),
        "google-groups": {"google_group", "ps_ministry", "ps_member_workgroup"},
        "rosters": {"drive_file", "ps_ministry", "ps_member_workgroup"},
        "calendars": {"calendar"},
        "constant-contact": {"ps_member_workgroup", "cc_list"},
    }


def test_a_dataset_nobody_makes_stops_the_portal(settings):
    """The datasets are checked as the modules load, so a module listed
    without its producer is E001 like any other bad manifest."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.GROUPS"]
    (error,) = checks.manifests(None)
    assert error.id == "sync_modules.E001"
    assert "no installed module produces the dataset 'parishsoft.core'" in error.msg


def test_references_are_found_wherever_they_are():
    """In a field, a union's chosen variant, lists, and groups inside a
    variant; None, an unknown variant and a wrong type hold none."""
    rules = registry.tree(GROUPS).child("rules")
    record = {"id": "r1", "group": "01abc", "sources": SOURCES}
    assert list(schema.references_in([record], rules)) == [
        Use("google_group", "01abc"),
        MINISTRY,
        Use("ps_ministry", 12),
        LEADERS,
    ]
    odd = {"group": 7, "sources": [{"type": "nope"}, SOURCES[1]]}
    assert list(schema.references_in(odd, rules.item)) == [LEADERS]
    for unreadable in (None, "x", [record], {"group": None, "sources": [None]}):
        assert list(schema.references_in(unreadable, rules.item)) == []
    # A bad item (no object, or one with no id) doesn't hide the others'.
    beside = [None, 7, {"group": "02b"}, {"id": "r3", "group": "03c"}]
    assert list(schema.references_in(beside, rules)) == [
        Use("google_group", "02b"),
        Use("google_group", "03c"),
    ]
    roster = {
        "spreadsheet": "1aB",
        "target": {
            "type": "ministry",
            "ministries": [3],
            "role_sheets": [{"name": "Leads", "spreadsheet": "2cD"}],
        },
    }
    item = registry.tree("rosters").child("rosters").item
    assert list(schema.references_in(roster, item)) == [
        Use("drive_file", "1aB"),
        Use("ps_ministry", 3),
        Use("drive_file", "2cD"),
    ]


@pytest.mark.parametrize("value", ["4417", True, 0, 4417.0, None])
def test_only_an_id_of_its_kinds_type_is_stored(value):
    """An ID is kept as the service gives it: never converted or guessed."""
    with pytest.raises(storage.Invalid):
        rule(sources=[{"type": "ministries", "ministries": [value]}])


# ---- Saving, History and Duplicate ----------------------------------------


def test_a_save_keeps_every_reference_missing_ones_too(signed_in, monkeypatch):
    """The form sends none, so a save of another field keeps each one, in
    a union and its lists as well; a missing one never stops a save
    (UI spec, back-end list)."""
    gone(monkeypatch, MINISTRY)
    record = rule(sources=SOURCES)
    page = address(record)
    data = sent(body(signed_in.get(page)), notify="office@example.org")
    headers = {**SCRIPT, "X-ParishKit-Region": "cf-region"}
    response = signed_in.post(page, data, headers=headers)
    assert response.status_code == 200, body(response)
    after = stored(record)
    assert (after["notify"], after["group"]) == ("office@example.org", "01abc")
    assert after["sources"] == SOURCES


def test_history_names_references():
    """A diff shows a reference as the pages do, never a bare number."""
    record = rule(sources=SOURCES)
    before = storage.newest(GROUPS).document
    fields = {k: v for k, v in stored(record).items() if k != "id"}
    fields["sources"] = [{"type": "ministries", "ministries": [12]}, SOURCES[1]]
    base = storage.record_base(GROUPS, record)
    storage.save_record(GROUPS, "rules", record, fields, actor=ADMIN, base=base)
    after = storage.newest(GROUPS).document
    shown = " ".join(map(str, schema.diff(before, after, registry.tree(GROUPS))))
    assert "Ministry 4417" in shown and "Google Group 01abc" in shown


def test_a_group_has_one_rule_and_duplicate_leaves_it_out(signed_in):
    """A unique reference: a second rule is refused without quoting an ID,
    and Duplicate copies the sources but not the group."""
    record = rule(sources=SOURCES)
    with pytest.raises(storage.Invalid) as refused:
        rule()
    assert set(refused.value.errors.values()) == {
        "Another rule already uses the same google group."
    }
    rule(group="01ABC")  # another group: such an ID is compared exactly
    rule(group="Choir@example.org")  # but an address is not
    with pytest.raises(storage.Invalid):
        rule(group="choir@example.org")
    html = body(signed_in.get(f"{PAGE}rules/new/?from={record}"))
    assert ">Google Group 01abc</p>" not in html
    assert {"Ministry 4417", "Ministry 12"} <= chips(html)


# ---- Names -----------------------------------------------------------------


def questions(client, asked, url, **headers):
    """How many times a page asks for names."""
    asked.clear()
    assert client.get(url, headers=headers).status_code == 200
    return len(asked)


def test_names_are_asked_for_once_however_many_are_shown(signed_in, monkeypatch):
    """The page, a table's read and a rule's page each ask one question;
    a comparison asks one more, for what only the old revision holds."""
    asked = called(monkeypatch, {MINISTRY: "Choir"})
    record = rule(sources=SOURCES)
    for number in range(20):
        sources = [{"type": "ministries", "ministries": [number + 100]}]
        rule(f"more-{number}", sources=sources)
    region = {**SCRIPT, "X-ParishKit-Region": "ct-rules"}
    assert questions(signed_in, asked, PAGE) == 1
    assert len(asked[0]) == 21 + 23  # each group, and what the sources hold
    assert questions(signed_in, asked, PAGE, **region) == 1
    assert questions(signed_in, asked, address(record)) == 1
    bases = {
        item["id"]: storage.record_base(GROUPS, item["id"])
        for item in storage.newest(GROUPS).document["rules"]
    }
    asked.clear()
    last = storage.delete_records(GROUPS, "rules", bases, actor=ADMIN)
    assert len(asked) == 2  # the summary's, and the comparison's
    url = f"{PAGE}?tab=history&compare={last.number}"
    assert questions(signed_in, asked, url) == 1


MANY = {"type": "ministries", "ministries": list(range(1, 21))}


def test_a_form_asks_for_its_names_once_when_it_is_refused_too(signed_in, monkeypatch):
    """A Duplicate's form, and the same one refused (a rule needs its
    group), ask one question for its 20 ministries, and the values stay."""
    record = rule(sources=[MANY])
    asked = called(monkeypatch, {Use("ps_ministry", 7): "Choir"})
    page = f"{PAGE}rules/new/?from={record}"
    assert questions(signed_in, asked, page) == 1
    data = sent(body(signed_in.get(page)))
    asked.clear()
    headers = {**SCRIPT, "X-ParishKit-Region": "cf-region"}
    response = signed_in.post(page, data, headers=headers)
    assert response.status_code == 400
    assert chips(body(response)) == {f"Ministry {number}" for number in range(1, 21)}
    assert len(asked) == 1


def test_a_bulk_change_asks_for_its_names_once(signed_in, monkeypatch):
    """The outcome's names, the summary's, the comparison's and the page
    that answers are a question each, however many rules are changed."""
    ids = [rule(f"0{number}") for number in range(9)]
    asked = called(monkeypatch, {Use("google_group", "00"): "Choir"})
    headers = {**SCRIPT, "X-ParishKit-Region": "ct-rules"}
    counts = []
    for chosen in (ids[:1], ids[1:]):
        data = {"action": "on", "ids": chosen}
        for each in chosen:
            data[f"base-{each}"] = str(storage.record_base(GROUPS, each))
        asked.clear()
        response = signed_in.post(f"{PAGE}rules/bulk/", data, headers=headers)
        assert response.status_code == 200
        counts.append(len(asked))
    assert counts == [4, 4]


def test_a_tables_refusal_asks_for_its_names_once(signed_in, monkeypatch):
    """Undoing a Delete whose groups have rules again names each record of
    each pair, with one question."""
    groups = ("01a", "02b", "03c")
    bases = {each: storage.record_base(GROUPS, each) for each in map(rule, groups)}
    undone = storage.delete_records(GROUPS, "rules", bases, actor=ADMIN)
    for group in groups:
        rule(group)
    asked = called(monkeypatch, {Use("google_group", "02b"): "Choir"})
    headers = {**SCRIPT, "X-ParishKit-Region": "ct-rules"}
    data = {"number": undone.number}
    response = signed_in.post(f"{PAGE}rules/undo/", data, headers=headers)
    assert response.status_code == 400
    message = response.json()["message"]
    for name in ("Google Group 01a", "Choir", "Google Group 03c"):
        assert f"Rules › {name} › Google Group: Another rule" in message
    assert len(asked) == 1


CONTACTS = "constant-contact"
MAPPINGS = f"/modules/{CONTACTS}/"


@pytest.fixture
def mappings(monkeypatch):
    """Three mappings, whose workgroups' names sort otherwise than their
    IDs."""
    names = {
        Use("ps_member_workgroup", 1): "Ushers",
        Use("ps_member_workgroup", 2): "choir",
        Use("cc_list", "a1"): "Weekly news",
    }
    asked = called(monkeypatch, names)
    for number, target in ((1, "a1"), (2, "b2"), (3, "c3")):
        add(CONTACTS, "mappings", workgroup=number, target=target)
    return asked


def test_a_reference_is_a_column_by_its_name(signed_in, mappings):
    """One that isn't unique has a column, shown, sorted and searched by
    its name; the unique one names the record instead."""
    html = body(signed_in.get(MAPPINGS))
    assert sorted(names(html)) == ["List b2", "List c3", "Weekly news"]
    for shown in ("Ushers", "choir", "Member workgroup 3"):
        assert re.search(rf"<td[^>]*>{shown}</td>", html)
    ordered = names(body(signed_in.get(f"{MAPPINGS}?sort=workgroup")))
    assert ordered == ["List b2", "List c3", "Weekly news"]
    ordered = names(body(signed_in.get(f"{MAPPINGS}?sort=-workgroup")))
    assert ordered == ["Weekly news", "List c3", "List b2"]
    assert names(body(signed_in.get(f"{MAPPINGS}?q=usher"))) == ["Weekly news"]


def test_a_record_without_its_unique_reference_goes_by_its_first(mappings):
    """A mapping whose list is missing (config failing its checks) is named
    by its workgroup, never as one with no name."""
    node = registry.tree(CONTACTS).child("mappings")
    assert schema.label({"id": "m1", "workgroup": 1}, node) == "Ushers"
    assert schema.label({"id": "m1"}, node) == "a mapping with no name"


def test_two_mappings_cant_fill_one_list(mappings):
    """Each would remove the other's members; one workgroup may still fill
    several lists."""
    with pytest.raises(storage.Invalid) as refused:
        add(CONTACTS, "mappings", workgroup=4, target="a1")
    assert set(refused.value.errors.values()) == {
        "Another mapping already uses the same list."
    }
    add(CONTACTS, "mappings", workgroup=1, target="d4")


# ---- Broken references in the table ----------------------------------------


@pytest.fixture
def three(monkeypatch):
    """Three rules, two of them using what Sync can no longer find."""
    rule("01a", sources=SOURCES)
    rule("02b", sources=[SOURCES[1]], enabled=True)
    rule("03c")
    return gone(monkeypatch, MINISTRY, LEADERS)


def test_broken_rules_are_counted_marked_and_filtered(signed_in, three):
    """The notice counts them, the Show filter lists them, and each says
    what is missing, once."""
    html = body(signed_in.get(PAGE))
    assert "2 rules use something that Sync can no longer find." in html
    assert "data-ct-broken>Show broken rules</button>" in html
    assert re.findall(r'id="ct-count-(\w+)-rules">(\d+)<', html) == [
        ("all", "3"),
        ("broken", "2"),
        ("off", "2"),
    ]
    html = body(signed_in.get(f"{PAGE}?status=broken"))
    assert names(html) == ["Google Group 01a", "Google Group 02b"]
    assert re.findall(r'<span class="cell-error">.*?<span>([^<]+)</span>', html) == [
        f"{MISSING} Ministry 4417; Member workgroup 88.",
        f"{MISSING} Member workgroup 88.",
    ]


def test_an_answer_brings_the_count_and_the_notice(signed_in, three):
    """A read or change in place updates both, outside the region."""
    headers = {**SCRIPT, "X-ParishKit-Region": "ct-rules"}
    response = signed_in.get(f"{PAGE}?status=broken", headers=headers)
    html = body(response)
    assert words(response).startswith("Showing 1–2 of 2 (3 in all)")
    assert '<template data-inplace-also="ct-count-broken-rules">2</template>' in html
    assert '<template data-inplace-also="ct-broken-rules"><div class="notice' in html


def test_nothing_broken_is_said_and_keeps_the_notices_room(signed_in, monkeypatch):
    """At zero the notice stays, its button held unseen; the filter says
    why it lists nothing (UI-R-031)."""
    gone(monkeypatch)
    rule()
    html = body(signed_in.get(f"{PAGE}?status=broken"))
    assert "No rule uses anything that Sync can no longer find." in html
    assert 'class="btn btn-sm notice-action ct-held"' in html
    assert "No rules are broken" in html
    assert "1 rule in all. None uses anything that Sync can no longer find." in html
    html = body(signed_in.get(f"{PAGE}?status=broken&q=x"))
    assert "No rules that are broken match “x”" in html


def test_what_is_broken_is_asked_once_for_the_whole_table(signed_in, three):
    """However many rules: one question, and no more queries."""
    signed_in.get(PAGE)  # whatever a first page looks up once
    three.clear()
    with CaptureQueriesContext(connection) as few:
        signed_in.get(PAGE)
    assert len(three) == 1
    for number in range(20):
        rule(f"more-{number}", sources=SOURCES)
    three.clear()
    with CaptureQueriesContext(connection) as many:
        signed_in.get(PAGE)
    assert len(three) == 1 and len(many) == len(few)


def test_a_missing_reference_is_named_once(signed_in, monkeypatch):
    """However many of the rule's sources use it."""
    gone(monkeypatch, MINISTRY)
    rule(sources=[SOURCES[0], SOURCES[0]])
    html = body(signed_in.get(PAGE))
    assert f"{MISSING} Ministry 4417.<" in html


@pytest.mark.parametrize(
    ("count", "named"),
    [(5, "1; 2; 3; 4; 5."), (6, "1; 2; 3; 4; 5 and 1 more.")],
)
def test_a_row_names_five_missing_things_of_each_service(
    signed_in, monkeypatch, count, named
):
    """The sentence once for each service, and then how many more."""
    lost = [Use("ps_ministry", number + 1) for number in range(count)]
    group = Use("google_group", "01abc")
    gone(monkeypatch, *lost, group)
    called(monkeypatch, {use: str(use.id) for use in lost})
    rule(sources=[{"type": "ministries", "ministries": [use.id for use in lost]}])
    html = body(signed_in.get(PAGE))
    assert f"{MISSING} {named}" in html
    assert (
        "No longer found in Google, or no longer shared with Sync's "
        "account: Google Group 01abc."
    ) in html
    assert html.count("no longer shared with") == 2


def test_names_that_read_the_same_are_told_apart(signed_in, monkeypatch):
    """A ministry and a workgroup are both "Lectors", and the rule still has
    a second "Ushers", which isn't missing."""
    ushers = Use("ps_ministry", 12)
    rule(sources=[*SOURCES, {"type": "ministries", "ministries": [13]}])
    gone(monkeypatch, MINISTRY, LEADERS, ushers)
    known = {MINISTRY: "Lectors", LEADERS: "Lectors", ushers: "Ushers"}
    called(monkeypatch, {**known, Use("ps_ministry", 13): "Ushers"})
    assert (
        f"{MISSING} Lectors (Ministry 4417); Ushers (Ministry 12); "
        "Lectors (Member workgroup 88).<"
    ) in body(signed_in.get(PAGE))


def test_a_table_that_lists_nothing_says_nothing_of_broken_rules(
    signed_in, monkeypatch
):
    """Rules not stored as a list can't be read, so the page never says
    that none of them is broken."""
    gone(monkeypatch, MINISTRY)
    rule(sources=SOURCES)
    newest = storage.newest(GROUPS)
    newest.document = {**newest.document, "rules": {"lost": True}}
    rewrite_revision(newest)
    html = body(signed_in.get(PAGE))
    assert "can't be listed" in html
    assert "can no longer find" not in html


def test_a_table_without_references_never_asks(signed_in, settings, monkeypatch):
    """A collection that can't hold one has neither the filter nor the
    notice, whatever is missing elsewhere."""
    settings.SYNC_MODULES = ["sync.fake_module.MANIFEST"]
    asked = gone(monkeypatch)
    html = body(signed_in.get("/modules/fake-module/"))
    assert asked == [] and "ct-broken-rules" not in html


# ---- Credentials -----------------------------------------------------------


def test_the_page_shows_each_slot_and_links_to_it(signed_in, settings):
    """Its state in the Credentials page's words, the credential's label,
    and where to choose it; never a value."""
    settings.SYNC_MODULES = ["sync.fake_module.slots.GROUPS"]
    html = body(signed_in.get("/modules/groups/"))
    section = html.split('<section class="cf-credentials"')[1].split("</section>")[0]
    assert section.count("Not set") == 2
    assert "Needed: what uses it fails until it is set" in section
    assert "Optional" in section
    assert 'href="/credentials/?module=groups&amp;slot=google.directory"' in section


def test_a_filled_slot_names_its_credential_not_its_value(signed_in, settings):
    """The label and state, with Change instead of Choose."""
    from .fake_module import slots as fake

    settings.SYNC_MODULES = ["sync.fake_module.slots.GROUPS"]
    fake.GROUPS.credentials["api"] = slots.Slot(("api_key",), "Extra key")
    try:
        slots.bind("groups", "api", api_key(label="Office key"), actor=ADMIN)
        html = body(signed_in.get("/modules/groups/"))
    finally:
        del fake.GROUPS.credentials["api"]
    section = html.split('<section class="cf-credentials"')[1].split("</section>")[0]
    row = next(r for r in section.split("<li>") if "Extra key" in r)
    assert "Office key" in row and "Valid" in row and "Not checked" in row
    assert ">Change<" in row and "ps-api-key" not in html


def test_the_page_shows_the_slots_of_syncs_own_that_it_uses(signed_in):
    """The download declares none of its own, but needs the core's
    ParishSoft connection: its state, and the core's own slot to fill."""
    page = "/modules/parishsoft/"
    html = body(signed_in.get(page))
    section = html.split('<section class="cf-credentials"')[1].split("</section>")[0]
    assert "ParishSoft connection" in section and "Not set" in section
    assert 'href="/credentials/?module=core&amp;slot=parishsoft"' in section
    slots.bind(slots.CORE, "parishsoft", api_key(label="Office key"), actor=ADMIN)
    html = body(signed_in.get(page))
    section = html.split('<section class="cf-credentials"')[1].split("</section>")[0]
    assert "Office key" in section and "ps-api-key" not in html


def test_a_module_without_slots_has_no_credentials_section(signed_in, settings):
    """Neither its own nor Sync's."""
    settings.SYNC_MODULES = ["sync.fake_module.MANIFEST"]
    assert "cf-credentials" not in body(signed_in.get("/modules/fake-module/"))


@pytest.mark.parametrize(
    ("region", "asks"),
    [
        ("ct-rules", 0),
        ("history-region", 0),
        (f"switch-{GROUPS}", 0),
        ("cf-region", 1),
        ("no-such-region", 1),  # answered with the whole page
        (None, 1),
    ],
)
def test_only_what_shows_the_slots_reads_their_states(
    signed_in, monkeypatch, region, asks
):
    """A table's read or History's paging opens no credential."""
    real, asked = slots.status, []

    def status(module, slot):
        """Note the question and answer it."""
        asked.append((module, slot))
        return real(module, slot)

    monkeypatch.setattr(slots, "status", status)
    headers = {**SCRIPT, "X-ParishKit-Region": region} if region else {}
    html = body(signed_in.get(PAGE, headers=headers))
    # Each once, for its section. The Preview button opens none.
    assert (asked.count((GROUPS, "google")), bool(asked)) == (asks, bool(asks))
    assert len(asked) == len(set(asked))
    assert ("cf-credentials" in html) is bool(asks)
