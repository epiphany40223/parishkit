"""Damaged module config (modules spec, "Damaged config"; #2216): stored
config whose SHAPE is broken (a group that isn't an object, a collection
that isn't a list of records with unique ids, a union whose type isn't a
single value), as against config whose values fail today's checks.

Every write from every damaged shape, through storage and through every
page, is a plain refusal, never a failure; the pages say what is damaged
and how to repair it (a whole Revert, or Reset to defaults); upgrades and
a run's read treat damage as a failure. A trip-wire checks that every
function that writes config goes through the one guard.
"""

import ast
import inspect
import pathlib
import re
from html.parser import HTMLParser

import pydantic
import pytest
from django.db.models import JSONField, Value

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.modules import forms, registry, schema, storage, upgrades
from parishkit.sync.modules.models import (
    ConfigRevision,
    ModuleState,
    RevisionWriteRefused,
    persisting,
)

from .fake_module import FakeConfig
from .revisions import plant_revision, rewrite_revision
from .test_modules_pages import (
    HANDLING,
    MODULE,
    NAME,
    SOURCES,
    B,
    cfg,
    region,
    rule_url,
    settings_form,
    status_words,
)
from .test_modules_upgrades import (  # noqa: F401 (sent: a fixture)
    sent,
    stored,
    version_1,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]

# Each damaged shape, made from the sound document stored before it, and
# the words that name it (titles and positions only, never a stored value).
TOP = "the settings aren't stored as a group of fields"
DAMAGES = {
    "collection-flag": (
        lambda doc: {**doc, "rules": True},
        "Rules is stored as On or Off, not a list",
    ),
    "collection-dict": (
        lambda doc: {**doc, "rules": {rule["id"]: rule for rule in doc["rules"]}},
        "Rules is stored as a group of fields, not a list",
    ),
    "junk-item": (
        lambda doc: {**doc, "rules": ["odd", *doc["rules"]]},
        "Rules › Rule 1 is stored as text, not a record",
    ),
    "id-less-items": (
        lambda doc: {**doc, "rules": [{"group": "a"}, {"group": "b"}, *doc["rules"]]},
        "Rules › Rule 1 has no id",
    ),
    "id-not-text": (
        lambda doc: {
            **doc,
            "rules": [{**doc["rules"][0], "id": [doc["rules"][0]["id"]]}],
        },
        "Rules › Rule 1 has no id",
    ),
    "repeated-id": (
        lambda doc: {
            **doc,
            "rules": [*doc["rules"], {**doc["rules"][0], "group": "c"}],
        },
        "Rules › Rule 2 has the same id as another record",
    ),
    "group-flag": (
        lambda doc: {**doc, "options": True},
        "Options is stored as On or Off, not a group of fields",
    ),
    "group-nothing": (
        lambda doc: {**doc, "options": None},
        "Options is stored as nothing, not a group of fields",
    ),
    "list-text": (
        lambda doc: {**doc, "keywords": "lectors"},
        "Keywords is stored as text, not a list",
    ),
    "type-list": (
        lambda doc: {
            **doc,
            "rules": [{**doc["rules"][0], "sources": [{"type": []}]}],
        },
        "Rules › Rule 1 › Sources › Source 1 has a type that isn't a single value",
    ),
    # The whole document not an object: every JSON kind.
    "top-null": (lambda doc: None, TOP),
    "top-list": (lambda doc: [], TOP),
    "top-text": (lambda doc: "text", TOP),
    "top-number": (lambda doc: 7, TOP),
    "top-bool": (lambda doc: True, TOP),
    "top-junk": (lambda doc: [doc, None, {"rules": True}], TOP),
}
TOPS = [kind for kind in DAMAGES if kind.startswith("top-")]


def stored_json(value):
    """``value`` as a revision stores it: JSON ``null`` itself for None
    (which Django would otherwise store as SQL NULL)."""
    return Value(None, JSONField()) if value is None else value


def damage(kind: str) -> dict:
    """Store a rule, a bulk change of it and then config damaged as
    ``kind``, written as stored (as a model change made without a new
    config_version would leave it). Returns the rule's id, the bulk
    revision, the last sound revision and the damaged one."""
    rule = storage.add_record(
        NAME,
        "rules",
        {"group": "lectors@example.org", "sources": SOURCES},
        actor=B,
    )[1]
    enabled = storage.find(storage.newest(NAME).document, "rules", rule)[1]["enabled"]
    bulk = storage.set_enabled(
        NAME, "rules", {rule: storage.record_base(NAME, rule)}, not enabled, actor=B
    )
    sound = storage.newest(NAME)
    make, _ = DAMAGES[kind]
    damaged = plant_revision(
        module=NAME,
        number=sound.number + 1,
        actor=B,
        config_version=sound.config_version,
        document=stored_json(make(sound.document)),
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    return {
        "rule": rule,
        "bulk": bulk.number,
        "sound": sound.number,
        "damaged": damaged.number,
    }


@pytest.fixture(params=list(DAMAGES))
def damaged(request):
    """Config damaged in each way in turn (``damage``), with its kind."""
    return {"kind": request.param, **damage(request.param)}


def unchanged(state) -> bool:
    """Whether nothing was saved after the damaged revision."""
    return storage.newest(NAME).number == state["damaged"]


# ---- The shape check -------------------------------------------------------


def test_each_broken_shape_is_named_plainly(damaged):
    """The problem names the field by its titles and a record by its
    position, never a stored value or id."""
    document = storage.newest(NAME).document
    problem = storage.structurally_sound(registry.get(NAME), document)
    assert problem == DAMAGES[damaged["kind"]][1]
    assert damaged["rule"] not in problem and "lectors" not in problem


@pytest.mark.parametrize(
    "values",
    [
        {"retries": "lots"},
        {"options": {"tone": "loud"}},
        {"display_name": {"not": "text"}},
        {"rules": [{"id": "r1", "group": "a", "sources": [{"type": "bogus"}]}]},
        {"digest": "weekly"},
    ],
)
def test_wrong_values_in_the_right_shape_are_not_damage(values):
    """Values that fail today's checks, in the shape their fields read,
    are config the form can still fix, not damage."""
    document = {**storage.newest(NAME).document, **values}
    assert storage.structurally_sound(registry.get(NAME), document) is None


def test_items_without_ids_never_share_one():
    """Two items that aren't records have no id at all: the identity check
    never calls them the same id (they are damage, said as such)."""
    assert (
        schema.record_problem({"rules": [None, None]}, {"rules": [None, None]}) is None
    )
    assert schema.record_problem({"rules": ["a", "a"]}, {"rules": ["a", "a"]}) == (
        "rules",
        schema.DUPLICATE_ID,
    )


# ---- The guard: every write ------------------------------------------------


def bases(state):
    """The rule's base, as a bulk change names it."""
    return {state["rule"]: storage.record_base(NAME, state["rule"])}


# Every writer but the repairs (a whole Revert or Reset, tested below),
# called as its page would. A new writer must be added here, or the
# trip-wire fails.
WRITES = {
    "save": lambda state: storage.save(
        NAME, {"retries": 4}, actor=B, base=storage.module_base(NAME)
    ),
    "save_record": lambda state: storage.save_record(
        NAME,
        "rules",
        state["rule"],
        {"group": "x@example.org"},
        actor=B,
        base=storage.record_base(NAME, state["rule"]),
    ),
    "add_record": lambda state: storage.add_record(
        NAME, "rules", {"group": "new@example.org"}, actor=B
    ),
    "duplicate": lambda state: storage.add_record(
        NAME,
        "rules",
        {"group": "copy@example.org"},
        actor=B,
        source=(state["rule"], storage.record_base(NAME, state["rule"])),
    ),
    "delete_records": lambda state: storage.delete_records(
        NAME, "rules", bases(state), actor=B
    ),
    "set_enabled": lambda state: storage.set_enabled(
        NAME, "rules", bases(state), True, actor=B
    ),
    "undo": lambda state: storage.undo(NAME, state["bulk"], actor=B),
}
REPAIRS = {"revert", "reset"}


@pytest.mark.parametrize("write", list(WRITES))
def test_every_write_to_damaged_config_is_refused_plainly(damaged, write):
    """Not a failure: a refusal naming the damage, and nothing saved."""
    with pytest.raises(storage.Refused) as refused:
        WRITES[write](damaged)
    assert refused.value.code == "damaged"
    assert DAMAGES[damaged["kind"]][1] in refused.value.message
    assert unchanged(damaged)


def test_a_revert_of_a_record_on_damaged_config_never_fails(damaged):
    """A record's revert is a repair only when its result passes today's
    checks (the damage was in that record); otherwise it is refused."""
    record = ("rules", damaged["rule"])
    try:
        storage.revert(
            NAME,
            damaged["sound"],
            actor=B,
            base=storage.record_base(NAME, damaged["rule"]),
            record=record,
        )
    except storage.Refused as refused:
        assert refused.code in ("damaged", "unrevertable", "not_found")
        assert unchanged(damaged)
    else:
        assert damaged["kind"] == "type-list"
        storage.current(NAME)  # repaired


def test_no_write_may_leave_damage_behind(monkeypatch):
    """A write's own result is checked too: even accepted as a part-fix of
    config that fails today's checks, a group saved as a flag is refused
    as damage, never stored."""
    storage.save(NAME, {"retries": 4}, actor=B, base=storage.module_base(NAME))
    revision = storage.newest(NAME)
    revision.document = {**revision.document, "retries": "lots"}
    rewrite_revision(revision)
    # As if the part-fix check let anything through.
    monkeypatch.setattr(storage, "toward_valid", lambda tree, changed, *rest: changed)
    with pytest.raises(storage.Refused) as refused:
        storage.save(NAME, {"options": True}, actor=B, base=storage.module_base(NAME))
    assert refused.value.code == "damaged"
    assert storage.newest(NAME).number == revision.number


def calls_write(function: ast.FunctionDef) -> bool:
    """Whether a function's body calls storage's ``write``."""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "write"
        for node in ast.walk(function)
    )


SYNC_SOURCE = pathlib.Path(storage.__file__).parent.parent


def package_functions():
    """Every (module stem, function) of Sync's source, all of
    src/parishkit/sync (the stem is the file's name, without .py)."""
    for path in SYNC_SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for function in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            yield path.stem, function


def revision_writes() -> set[tuple[str, str]]:
    """Every (module, function) of Sync's source that creates, changes or
    deletes a ConfigRevision row through its manager (a second, static
    layer: the model refuses these at run time anyway)."""
    changes = {"create", "bulk_create", "update", "update_or_create", "delete"}
    return {
        (stem, function.name)
        for stem, function in package_functions()
        if any(
            isinstance(node, ast.Attribute)
            and node.attr in changes
            and "ConfigRevision" in ast.unparse(node.value)
            for node in ast.walk(function)
        )
    }


def revision_savers() -> set[tuple[str, str]]:
    """Every (module, function) of Sync's source that saves a revision
    through ``storage.new_revision``."""
    return {
        (stem, function.name)
        for stem, function in package_functions()
        if any(
            isinstance(node, ast.Call)
            and ast.unparse(node.func) in ("new_revision", "storage.new_revision")
            for node in ast.walk(function)
        )
    }


def test_every_config_write_goes_through_the_guard():
    """The trip-wire: every public function that writes config calls
    write() (whose guard refuses damaged config) and is listed in
    storage.WRITERS, and each one is tested above on every damaged shape.
    The only other revisions are revision 1, from the defaults, and an
    upgrade. All three save through storage.new_revision, the only code
    that creates a revision, which checks the final, normalized document's
    shape right before saving it (tested below). The model enforces that at
    run time (test_a_revision_is_written_only_through_new_revision); this
    static scan of all of Sync's source is a cheap second layer, and finds
    no use of the test-only escape hatch outside its definition."""
    tree = ast.parse(inspect.getsource(storage))
    writers = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and node.name != "write"
        and calls_write(node)
    }
    assert writers == set(storage.WRITERS)
    tested = (set(WRITES) - {"duplicate"}) | REPAIRS
    assert tested == set(storage.WRITERS)
    assert revision_writes() == {("storage", "new_revision")}
    assert revision_savers() == {
        ("storage", "write"),
        ("storage", "newest"),
        ("upgrades", "upgrade"),
    }
    assert "structurally_sound" in inspect.getsource(storage.new_revision)
    hatch = [
        path.relative_to(SYNC_SOURCE)
        for path in SYNC_SOURCE.rglob("*.py")
        if "direct_writes_for_tests" in path.read_text()
    ]
    assert hatch == [pathlib.Path("modules/models.py")]


def test_a_revision_is_written_only_through_new_revision():
    """Revisions are append-only and saved only by storage.new_revision:
    the model refuses a create elsewhere, an instance save (new or
    stored), a change to a stored row, and every bulk or in-place write;
    new_revision still saves."""
    revision = storage.newest(NAME)  # revision 1, through new_revision
    stored_actor = revision.actor
    fields = dict(
        module=NAME,
        number=revision.number + 1,
        actor=B,
        config_version=revision.config_version,
        document=revision.document,
        kind="save",
        collections=revision.collections,
    )
    rows = ConfigRevision.objects.filter(module=NAME)
    forbidden = [
        lambda: ConfigRevision.objects.create(**fields),
        lambda: ConfigRevision(**fields).save(),
        lambda: rewrite_in_place(revision),
        lambda: rows.update(document={}),
        lambda: ConfigRevision.objects.update(actor="x"),
        lambda: ConfigRevision.objects.bulk_create([ConfigRevision(**fields)]),
        lambda: ConfigRevision.objects.bulk_update([revision], ["actor"]),
        lambda: ConfigRevision.objects.get_or_create(**fields),
        lambda: ConfigRevision.objects.update_or_create(**fields),
        lambda: rows.delete(),
        lambda: revision.delete(),
    ]
    for write in forbidden:
        with pytest.raises(RevisionWriteRefused):
            write()
    # Even inside new_revision's window, a stored row is never changed.
    with persisting(), pytest.raises(RevisionWriteRefused):
        rewrite_in_place(revision)
    assert list(rows.values_list("number", "actor")) == [(1, stored_actor)]
    assert ConfigRevision.objects.get(pk=revision.pk).document == revision.document
    storage.save(NAME, {"retries": 4}, actor=B, base=storage.module_base(NAME))
    assert storage.newest(NAME).number == 2


def rewrite_in_place(revision):
    """Change a stored revision and save it (refused)."""
    revision.actor = "someone else"
    revision.save()


# ---- The pages ---------------------------------------------------------------


class Inputs(HTMLParser):
    """The editable controls (input, select, textarea) of a page outside
    the forms that only repair, read or switch: the switch, History's
    paging (history-nav), a collection table's reads (ct-nav-<name>:
    search, the Show filter, rows per page), and the Revert and Reset
    dialogs. A job's schedule (data-sched) is no part of the config, so its
    form stays: a job can be turned off while its module's config is damaged."""

    ALLOWED = {"history-nav", "revert-dialog", "reset-dialog"}

    def __init__(self):
        super().__init__()
        self.depth = 0  # inside an allowed form or dialog
        self.stack = []
        self.found = []

    def handle_starttag(self, tag, attrs):
        """Count a control outside an allowed container."""
        attrs = dict(attrs)
        if tag in ("form", "dialog"):
            allowed = (
                attrs.get("id", "") in self.ALLOWED
                or attrs.get("id", "").startswith(("switch-form-", "ct-nav-"))
                or "data-sched" in attrs
            )
            self.stack.append(allowed)
            self.depth += allowed
        elif tag in ("input", "select", "textarea") and not self.depth:
            reads = attrs.get("form", "") == "history-nav" or attrs.get(
                "form", ""
            ).startswith("ct-nav-")
            if not reads and attrs.get("type") != "hidden":
                self.found.append(attrs.get("id") or attrs.get("name"))

    def handle_endtag(self, tag):
        """Leave a form or dialog."""
        if tag in ("form", "dialog") and self.stack:
            self.depth -= self.stack.pop()


def editable(body: str) -> list:
    """The editable controls in a page's content (cf-region, without the
    shell's own forms) that aren't a repair, read or switch."""
    parser = Inputs()
    parser.feed(body)
    return parser.found


def content(client, url: str) -> str:
    """A page's content: its cf-region, as the in-place helper reads it."""
    response = client.get(url, headers=region("cf-region"))
    assert response.status_code == 200
    return response.content.decode()


def test_every_page_shows_damaged_config_and_its_repair(signed_in, damaged):
    """The module's page, a record's page, Add and History open and say
    what is damaged and how to repair it, with no inputs but the repairs
    (Revert, Reset), History's paging and the switch: the config is shown
    as text. Add and Duplicate are unavailable with the reason (UI-R-013)."""
    words = DAMAGES[damaged["kind"]][1].replace("'", "&#x27;")
    words = words[0].upper() + words[1:]
    body = signed_in.get(MODULE).content.decode()
    assert "This module's stored settings are damaged" in body
    assert words in body
    assert f"revert Fake module to revision {damaged['sound']}" in body
    assert 'id="reset-open"' in body and 'id="reset-dialog"' in body
    assert 'id="cf-form"' not in body and 'id="cf-view"' in body
    assert editable(content(signed_in, MODULE)) == []
    # No table action at all but the repair (no Add, bulk bar, selection
    # or row actions); the table's reads stay.
    for action in ('id="ct-add-rules"', "data-ct-bulk", "data-ct-delete", "ct-check"):
        assert action not in body, action
    assert 'id="ct-nav-rules"' in body
    assert f'href="{MODULE}rules/new/"' not in body
    assert editable(content(signed_in, f"{MODULE}?tab=history")) == []
    new = signed_in.get(f"{MODULE}rules/new/").content.decode()
    assert "stored settings are damaged" in new and 'id="cf-form"' not in new
    assert editable(content(signed_in, f"{MODULE}rules/new/")) == []
    record = signed_in.get(rule_url(damaged["rule"]))
    if record.status_code == 200:
        page = record.content.decode()
        assert 'id="cf-duplicate" aria-disabled="true"' in page
        assert "stored settings are damaged" in page
        assert editable(content(signed_in, rule_url(damaged["rule"]))) == []
    else:  # no record with that id to show: not a list, or an id not text
        assert damaged["kind"] in (
            "collection-flag",
            "collection-dict",
            "id-not-text",
            *TOPS,
        )
        assert record.status_code == 404


def test_healthy_pages_have_their_inputs(signed_in):
    """The check above finds a form's inputs (it would pass vacuously
    otherwise)."""
    assert editable('<form id="cf-form"><input name="cfg:retries"></form>') == [
        "cfg:retries"
    ]
    assert editable(content(signed_in, MODULE))
    assert editable('<form id="history-nav"><input name="page"></form>') == []


# What Reset's confirmation says it discards, for each damaged shape:
# records counted, never an item that isn't one, and what can't be counted
# said so.
LOST = {
    "collection-flag": "the stored rules, which can't be counted",
    "collection-dict": "the stored rules, which can't be counted",
    "junk-item": "1 rule",
    "id-less-items": "1 rule",
    "id-not-text": "0 rules",
    "repeated-id": "2 rules",
    **dict.fromkeys(TOPS, "the stored settings and records, which can't be counted"),
}


def test_resets_confirmation_counts_what_is_lost_honestly(signed_in, damaged):
    """The Reset dialog names what it discards as stored now."""
    body = signed_in.get(MODULE).content.decode()
    lost = LOST.get(damaged["kind"], "1 rule").replace("'", "&#x27;")
    assert f"Every setting and record of Fake module (stored now: {lost})" in body


def test_a_healthy_module_offers_no_reset_and_refuses_one(signed_in):
    """Reset only repairs damage: on healthy config the page offers none,
    and a posted Reset is refused with the reason storage.can_reset gives,
    with nothing saved (the page and storage share the one check)."""
    storage.add_record(NAME, "rules", {"group": "lectors@example.org"}, actor=B)
    newest = storage.newest(NAME)
    assert storage.can_reset(NAME, newest).message == storage.NOT_DAMAGED
    body = signed_in.get(MODULE).content.decode()
    assert 'id="reset-open"' not in body and 'id="reset-dialog"' not in body
    response = signed_in.post(
        f"{MODULE}reset/", {"base": str(newest.number)}, headers=region("cf-region")
    )
    assert response.status_code == 409
    assert response.json() == {"error": "not_damaged", "message": storage.NOT_DAMAGED}
    assert storage.newest(NAME).number == newest.number


def test_a_page_judged_damaged_is_out_of_date_once_repaired(signed_in):
    """Damage is shown, and Reset offered, against the revision judged
    damaged: if a repair is saved between that read and the page, the
    page's Reset is out of date, never a reset of the repaired config."""
    first = damaged_from_the_start()
    real = storage.current

    def repaired_meanwhile(name):
        """Judge the damaged revision, then another session repairs it."""
        try:
            return real(name)
        except storage.Damaged:
            plant_revision(
                module=NAME,
                number=2,
                actor=B,
                config_version=first.config_version,
                document=FakeConfig().model_dump(mode="json"),
                kind="revert",
                touched={"module": True, "records": []},
                collections=["rules"],
            )
            raise

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(storage, "current", repaired_meanwhile)
        body = signed_in.get(MODULE).content.decode()
    assert 'name="base" value="1"' in body
    response = signed_in.post(
        f"{MODULE}reset/", {"base": "1"}, headers=region("cf-region")
    )
    assert response.status_code == 409
    assert storage.newest(NAME).number == 2


def test_every_write_from_a_damaged_page_is_refused_plainly(signed_in, damaged):
    """Save, a record's save, Add, Duplicate and Revert to the damaged
    revision itself: a plain refusal (409, or 404 for a record the
    damaged config doesn't hold), never a 500, and nothing saved."""
    rule = damaged["rule"]
    posts = [
        (MODULE, settings_form(retries="4")),
        (
            rule_url(rule),
            cfg(
                {
                    "base": "1",
                    "group": "x@example.org",
                    "enabled": "on",
                    "priority": "5",
                    **HANDLING,
                }
            ),
        ),
        (
            f"{MODULE}rules/new/",
            cfg(
                {
                    "group": "new@example.org",
                    "enabled": "on",
                    "priority": "5",
                    **HANDLING,
                }
            ),
        ),
        (
            f"{MODULE}rules/new/",
            cfg(
                {
                    "from": rule,
                    "from_base": str(damaged["sound"]),
                    "group": "c@example.org",
                    "enabled": "on",
                    "priority": "5",
                    **HANDLING,
                }
            ),
        ),
        (
            f"{MODULE}revert/",
            {"number": str(damaged["damaged"]), "base": str(damaged["damaged"])},
        ),
    ]
    for url, data in posts:
        response = signed_in.post(url, data, headers=region("cf-region"))
        assert response.status_code in (404, 409), url
        assert response.json()["message"], url
    assert unchanged(damaged)


def test_comparing_damaged_config_shows_what_it_can(signed_in, damaged):
    """Compare never fails on a damaged revision: a part not in its
    field's shape is "can't be shown (stored as …)" (a repeated id, or a
    group stored as nothing, still reads as records and fields); the
    outcome is said."""
    response = signed_in.get(
        f"{MODULE}?tab=history&compare={damaged['damaged']}",
        headers=region("history-region"),
    )
    assert response.status_code == 200
    assert status_words(response) == (
        f"Showing the changes in revision {damaged['damaged']}."
    )
    body = response.content.decode()
    assert "Changes from revision" in body
    if damaged["kind"] not in ("repeated-id", "group-nothing"):
        assert "can&#x27;t be shown (stored as" in body


def test_reverting_to_a_sound_revision_repairs_it(signed_in, damaged):
    """A whole Revert to a revision that passes today's checks is the
    repair: saved as a new revision, and the notice goes."""
    response = signed_in.post(
        f"{MODULE}revert/",
        {"number": str(damaged["sound"]), "base": str(damaged["damaged"])},
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    newest = storage.newest(NAME)
    assert (newest.number, newest.kind) == (damaged["damaged"] + 1, "revert")
    storage.current(NAME)
    assert "stored settings are damaged" not in response.content.decode()


def damaged_from_the_start():
    """Config damaged in its only revision: nothing to revert to."""
    document = FakeConfig().model_dump(mode="json")
    return plant_revision(
        module=NAME,
        number=1,
        actor=B,
        config_version=registry.get(NAME).config_version,
        document={**document, "options": True},
        kind="create",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


def test_reset_to_defaults_repairs_it_and_is_audited(signed_in):
    """With no revision to revert to, Reset (offered as the defaults pass)
    replaces everything with the defaults, as a "reset" revision."""
    damaged_from_the_start()
    body = signed_in.get(MODULE).content.decode()
    assert "No earlier revision passes today's checks" in body
    assert "Every setting and record of Fake module (stored now: 0 rules)" in body
    response = signed_in.post(
        f"{MODULE}reset/", {"base": "1"}, headers=region("cf-region")
    )
    assert response.status_code == 200
    assert status_words(response) == (
        "Reset to the defaults. Saved as revision 2; the next run uses it."
    )
    newest = storage.newest(NAME)
    assert (newest.kind, newest.summary) == ("reset", "Reset to the module's defaults")
    assert newest.document == storage.defaults(NAME)
    assert AuditRecord.objects.filter(action="module.config.reset").count() == 1
    # A stale page's Reset is out of date.
    again = signed_in.post(
        f"{MODULE}reset/", {"base": "1"}, headers=region("cf-region")
    )
    assert again.status_code == 409 and again.json()["error"] == "out_of_date"


@pytest.fixture
def failing_defaults(fake_module):
    """The fake module's model, with a check its defaults fail (a model
    validator needing a value the defaults leave empty)."""
    from pydantic import model_validator

    original = fake_module.config_model

    class Strict(original):
        """The same fields; the report address required."""

        @model_validator(mode="after")
        def needs_report_to(self):
            """A check the defaults fail."""
            if not self.report_to:
                raise ValueError("Enter a report address.")
            return self

    object.__setattr__(fake_module, "config_model", Strict)
    yield
    object.__setattr__(fake_module, "config_model", original)


def test_with_failing_defaults_no_reset_is_offered(signed_in, failing_defaults):
    """Defaults that fail today's checks are no repair: Reset isn't
    offered (and is refused if posted), and with no revision to revert to
    the notice says how to restore Sync's database from a backup."""
    damaged_from_the_start()
    assert storage.defaults(NAME) is None
    body = signed_in.get(MODULE).content.decode()
    assert 'id="reset-open"' not in body and 'id="reset-dialog"' not in body
    assert "neither do the module's defaults" in body
    assert "Restore Sync's database from a backup on the server" in body
    response = signed_in.post(
        f"{MODULE}reset/", {"base": "1"}, headers=region("cf-region")
    )
    assert response.status_code == 409
    assert response.json() == {
        "error": "unresettable",
        "message": storage.UNRESETTABLE,
    }
    assert storage.newest(NAME).number == 1


@pytest.fixture
def none_as_empty(fake_module):
    """The fake module's model, reading Keywords stored as nothing (a
    broken shape) as an empty list: a "before" validator that normalizes
    the damage away."""
    from pydantic import field_validator

    original = fake_module.config_model

    class Lenient(original):
        """The same fields; Keywords stored as nothing read as none."""

        @field_validator("keywords", mode="before")
        @classmethod
        def none_is_empty(cls, value):
            """Nothing becomes an empty list."""
            return [] if value is None else value

    object.__setattr__(fake_module, "config_model", Lenient)
    yield
    object.__setattr__(fake_module, "config_model", original)


def keywords_as_nothing(number):
    """The defaults with Keywords stored as nothing, as revision ``number``."""
    return plant_revision(
        module=NAME,
        number=number,
        actor=B,
        config_version=registry.get(NAME).config_version,
        document={**storage.defaults(NAME), "keywords": None},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


def test_a_reset_is_written_when_validation_normalizes_the_damage(none_as_empty):
    """Damage the model's validator reads as the defaults is still damage
    stored: Reset compares the defaults with what is stored, not with its
    normalized form, so it is saved and repairs it."""
    keywords_as_nothing(1)
    assert storage.can_reset(NAME, storage.newest(NAME)) is None
    revision = storage.reset(NAME, actor=B, base=1)
    assert revision is not None and revision.number == 2
    assert revision.document["keywords"] == []
    storage.current(NAME)  # no longer damaged


def test_a_revert_is_written_when_validation_normalizes_the_damage(none_as_empty):
    """The same for a whole Revert to a sound revision equal to the
    damaged one once normalized."""
    stored(3, storage.defaults(NAME))
    keywords_as_nothing(2)
    revision = storage.revert(NAME, 1, actor=B, base=2)
    assert revision is not None and revision.number == 3
    assert revision.document["keywords"] == []
    storage.current(NAME)


@pytest.fixture
def judged(monkeypatch):
    """Counts the revisions restorable() judges (each one upgraded and
    validated), starting with nothing kept from an earlier test."""
    monkeypatch.setattr(storage, "RESTORABLE", {})
    calls = []
    real = storage.upgrade_document

    def counting(*args, **kwargs):
        """upgrade_document, counted."""
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(storage, "upgrade_document", counting)
    return calls


def test_the_restorable_revision_is_worked_out_once_per_newest(
    signed_in, judged, monkeypatch
):
    """Every page of a damaged module names its repair, but the history is
    judged once for the newest revision: not again for another page or a
    page of History; and any write drops it."""
    damaged = damage("group-flag")
    assert storage.restorable(NAME) == damaged["sound"]
    once = len(judged)
    assert once
    signed_in.get(MODULE)
    signed_in.get(f"{MODULE}?tab=history&rows=25", headers=region("history-region"))
    signed_in.get(rule_url(damaged["rule"]))
    assert len(judged) == once
    # A write drops it, whatever else stayed the same.
    monkeypatch.setattr(storage, "restorable_key", lambda *args: "same")
    assert storage.restorable(NAME) == damaged["sound"]
    storage.revert(NAME, damaged["sound"], actor=B, base=damaged["damaged"])
    once = len(judged)  # the revert upgrades its revision too
    storage.restorable(NAME)
    assert len(judged) > once


def test_the_restorable_revision_follows_the_code_that_judges_it(judged, fake_module):
    """New code judging the history (an update's model) judges it again."""
    damaged = damage("group-flag")
    assert storage.restorable(NAME) == damaged["sound"]
    once = len(judged)
    assert storage.restorable(NAME) == damaged["sound"]
    assert len(judged) == once

    class Updated(FakeConfig):
        """The same fields, from new code."""

    object.__setattr__(fake_module, "config_model", Updated)
    try:
        assert storage.restorable(NAME) == damaged["sound"]
    finally:
        object.__setattr__(fake_module, "config_model", FakeConfig)
    assert len(judged) > once


def test_a_failed_comparison_says_its_problem(signed_in):
    """A comparison that can't be made says why on the status line, never
    "Showing the changes" (UI-R-010)."""
    stored(1, version_1(retries="lots"))
    plant_revision(
        module=NAME,
        number=2,
        actor=B,
        config_version=3,
        document=registry.get(NAME).config_model().model_dump(mode="json"),
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    response = signed_in.get(
        f"{MODULE}?tab=history&compare=2", headers=region("history-region")
    )
    assert response.status_code == 200
    assert status_words(response).startswith("Revision 2 can't be compared")


# ---- Readers ------------------------------------------------------------------


def test_read_only_summaries_and_titles_never_fail_on_odd_shapes():
    """A union whose type is a list, a group stored as a flag, a list
    stored as text: summarized as what is stored, never a failure."""
    tree = registry.tree(NAME)
    sources = schema.collections(tree)["rules"].item.child("sources")
    assert forms.summary([{"type": []}], sources) == (
        "can't be shown (stored as a list)"
    )
    assert schema.item_title({"type": {}}, sources, 0) == "Source 1"
    options = tree.child("options")
    assert forms.summary(True, options) == "can't be shown (stored as On or Off)"
    changes = schema.diff({"options": True}, {"options": {"tone": "warm"}}, tree)
    assert [(c.where, c.old, c.new) for c in changes] == [
        ("Options", "can't be shown (stored as On or Off)", "Set")
    ]
    changes = schema.diff({"rules": [1, "x"]}, {"rules": True}, tree)
    assert [(c.old, c.new) for c in changes] == [
        ("can't be shown (stored as a list)", "can't be shown (stored as On or Off)")
    ]


@pytest.mark.parametrize(
    ("value", "words"),
    [
        (True, "On"),
        (False, "Off"),
        ("maybe", "Maybe (not a valid choice)"),
        ("no", "No (not a valid choice)"),
        (2, "2 (not a valid choice)"),
        (0, "0 (not a valid choice)"),
        ("", "Not set (not a valid choice)"),
        ({"on": True}, "can't be shown (stored as a group of fields)"),
    ],
)
def test_read_only_on_off_is_said_only_for_true_or_false(value, words):
    """The damaged view's read-only text says what the editable form would
    (Field.odd): On or Off only for a stored true or false, never a
    confident On for "maybe" or Off for 0."""
    assert forms.summary(value, registry.tree(NAME).child("notify")) == words


def test_a_list_item_of_another_kind_reads_as_the_form_would_say_it():
    """A read-only list of scalars says each item as Compare does: nothing
    as "can't be shown (stored as nothing)", never "None"."""
    keywords = registry.tree(NAME).child("keywords")
    assert forms.summary(["a", None, 5], keywords) == (
        "a; can't be shown (stored as nothing); 5"
    )


ODD_ON_OFF = [
    ("maybe", "Maybe (not a valid choice)"),
    ("off", "Off (not a valid choice)"),
    ({}, "can't be shown (stored as a group of fields)"),
    ([], "can't be shown (stored as a list)"),
]


@pytest.mark.parametrize(("value", "words"), ODD_ON_OFF)
def test_compare_says_an_odd_on_off_as_the_form_does(value, words):
    """Compare reads a stored value with the read-only view's words
    (schema.display): never "On" for the text "off" or "maybe", nor "Off"
    for an empty object or list."""
    changes = schema.diff({"notify": True}, {"notify": value}, registry.tree(NAME))
    assert [(c.where, c.old, c.new) for c in changes] == [("Send reports", "On", words)]
    assert forms.summary(value, registry.tree(NAME).child("notify")) == words


@pytest.mark.parametrize(("value", "words"), ODD_ON_OFF)
def test_history_says_an_odd_on_off_as_the_form_does(signed_in, value, words):
    """The same in History's Compare panel, for config that fails today's
    checks (so it is compared as stored, not as the model reads it)."""
    document = registry.get(NAME).config_model().model_dump(mode="json")
    document["retries"] = "lots"
    stored(3, document)
    stored(3, {**document, "notify": value}, number=2)
    response = signed_in.get(
        f"{MODULE}?tab=history&compare=2", headers=region("history-region")
    )
    body = response.content.decode().replace("&#x27;", "'")
    assert f'<span class="cf-diff-value">{words}</span>' in body
    assert '<span class="cf-diff-value">On</span>' in body


def test_read_only_choices_are_said_by_their_labels():
    """A choice reads as the form labels it, and one outside its choices
    is said to be invalid, as the form says."""
    leaving = registry.tree(NAME).child("options").child("when_leaving")
    assert forms.summary("keep", leaving) == "Keep"
    assert forms.summary("vanish", leaving) == "Vanish (not a valid choice)"
    assert forms.summary(["keep"], leaving) == "can't be shown (stored as a list)"


def test_the_damaged_view_says_an_odd_on_off_as_the_form_does(signed_in):
    """Damaged config holding "maybe" in an On/Off: the read-only view
    never shows it as On."""
    document = registry.get(NAME).config_model().model_dump(mode="json")
    document.update(notify="maybe", rules={"not": "a list"})
    stored(3, document)
    body = content(signed_in, MODULE)
    shown = re.search(
        r'Send reports</span>\s*<p class="cf-readonly-value">([^<]*)<', body
    )
    assert shown.group(1) == "Maybe (not a valid choice)"


# ---- Runs and upgrades -------------------------------------------------------


def test_a_run_refuses_damaged_config_with_its_reason(damaged):
    """The config a run reads (storage.current) is refused, saying what is
    damaged; #2214's runner records that as a failed run."""
    with pytest.raises(storage.Damaged) as refused:
        storage.current(NAME)
    assert refused.value.problem == DAMAGES[damaged["kind"]][1]
    assert "can't run until they are repaired" in refused.value.message


def damaging_upgrade(document):
    """An upgrade step that leaves a group stored as a flag."""
    return {**document, "options": True}


def test_an_upgrade_that_damages_config_fails_and_blocks_the_update(
    fake_module,
    monkeypatch,
    maintenance_flag,
    sent,  # noqa: F811
    client,
):
    """During an update, for a module that is on: a failed upgrade, so
    health fails and the updater rolls back; nothing is saved."""
    maintenance_flag.touch()
    monkeypatch.setitem(fake_module.upgrades, 2, damaging_upgrade)
    stored(1, version_1())
    ModuleState.objects.create(module=NAME, enabled=True)
    assert upgrades.upgrade_all() == [NAME]
    state = ModuleState.objects.get(module=NAME)
    assert state.enabled and state.upgrade_failed_in_update
    assert state.upgrade_error == (
        "the upgrade left the settings damaged (Options is stored as On or Off, "
        "not a group of fields)"
    )
    assert client.get("/health").status_code == 503
    assert ConfigRevision.objects.count() == 1


def test_an_upgrade_that_damages_config_turns_the_module_off(
    fake_module,
    monkeypatch,
    sent,  # noqa: F811
):
    """Outside an update the module is turned off, as for any failure."""
    monkeypatch.setitem(fake_module.upgrades, 2, damaging_upgrade)
    stored(1, version_1())
    ModuleState.objects.create(module=NAME, enabled=True)
    assert upgrades.upgrade_all() == [NAME]
    state = ModuleState.objects.get(module=NAME)
    assert not state.enabled
    assert state.upgrade_error.startswith("the upgrade left the settings damaged")


def test_an_upgrade_whose_model_damages_config_fails(fake_module, sent):  # noqa: F811
    """The shape is checked on the final, normalized document: a model
    whose serializer dumps a group as null fails the upgrade (recorded as
    a failure), and nothing is saved."""

    class Nulling(FakeConfig):
        """The same fields, dumping Options as null."""

        @pydantic.field_serializer("options")
        def drop(self, options):
            """Options as nothing."""
            return None

    stored(1, version_1())
    ModuleState.objects.create(module=NAME, enabled=True)
    object.__setattr__(fake_module, "config_model", Nulling)
    try:
        assert upgrades.upgrade_all() == [NAME]
    finally:
        object.__setattr__(fake_module, "config_model", FakeConfig)
    state = ModuleState.objects.get(module=NAME)
    assert not state.enabled
    assert state.upgrade_error.startswith("the upgrade left the settings damaged")
    assert ConfigRevision.objects.count() == 1


def test_a_revision_is_never_saved_damaged(fake_module):
    """new_revision, the one place a revision is created, refuses a
    damaged document with the caller's refusal, whatever the caller
    checked before."""
    manifest = registry.get(NAME)
    document = {**FakeConfig().model_dump(mode="json"), "options": None}
    with pytest.raises(storage.UpgradeFailed, match="Options"):
        storage.new_revision(
            manifest,
            document,
            storage.UpgradeFailed,
            number=1,
            actor=B,
            kind="upgrade",
        )
    assert not ConfigRevision.objects.exists()


def test_ids_of_odd_items_are_none():
    """Record identity (upgrades, History) reads an item that isn't a
    record, or whose id isn't text, as having no id."""
    document = {"rules": [{"id": ["r1"]}, "odd", {"id": "r2"}], "keywords": "x"}
    assert schema.ids_in(document, ["rules", "keywords"]) == {
        "rules": [None, None, "r2"]
    }


# ---- Any JSON value ----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        [None, [[]], {"rules": "x"}],
        "text",
        "",
        7,
        -1.5,
        True,
        False,
        {"rules": [[[{"id": []}]]]},
        {"options": [{"tone": None}], "keywords": {"a": [1]}},
        {"rules": [{"id": "r", "sources": [[], None, {"type": {"type": []}}]}]},
        {"rules": [{"id": "r", "sources": {"type": "ministry"}}]},
    ],
)
def test_the_shape_check_is_total(value):
    """Any JSON value, nested junk included, gets a plain problem and
    never an exception."""
    problem = storage.structurally_sound(registry.get(NAME), value)
    assert isinstance(problem, str) and problem


@pytest.mark.parametrize("kind", TOPS)
def test_every_reader_reads_a_document_that_isnt_an_object(kind):
    """A whole document stored as any JSON value but an object reads as
    having no fields and no records, never a failure."""
    value = DAMAGES[kind][0](FakeConfig().model_dump(mode="json"))
    tree = registry.tree(NAME)
    assert storage.items_of(value, "rules") == []
    assert storage.find(value, "rules", "r1") == (None, None)
    assert storage.module_part(value, ["rules"]) == {}
    assert storage.records_by_id(value, ["rules"]) == {}
    assert schema.record_ids(value, tree) == {"rules": []}
    assert storage.touched(value, {}, tree) == {"module": False, "records": []}
    with pytest.raises(storage.Invalid):
        storage.validate(NAME, value)
    changes = schema.diff(FakeConfig().model_dump(mode="json"), value, tree)
    assert [(c.where, c.old) for c in changes] == [("The settings", "Set")]
    assert changes[0].new.startswith("can't be shown (stored as ")


def test_reset_repairs_every_damaged_shape(signed_in, damaged):
    """Reset to defaults from any damaged shape: saved, and the module
    reads again."""
    response = signed_in.post(
        f"{MODULE}reset/",
        {"base": str(damaged["damaged"])},
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert storage.newest(NAME).kind == "reset"
    storage.current(NAME)


def test_an_old_damaged_revision_doesnt_block_the_repair(signed_in):
    """A whole document that isn't an object, in an older revision, is
    passed over when the notice names the revision to revert to."""
    damage("top-list")
    sound = storage.newest(NAME).number - 1
    assert storage.restorable(NAME) == sound
    plant_revision(
        module=NAME,
        number=sound + 2,
        actor=B,
        config_version=registry.get(NAME).config_version,
        document="junk",
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    assert storage.restorable(NAME) == sound
    assert signed_in.get(MODULE).status_code == 200


# ---- One check per action, for the page and for storage ---------------------


def test_reverting_waits_for_the_upgrade_on_the_page_too(signed_in):
    """While the newest config isn't upgraded, History shows every Revert
    unavailable with the reason storage refuses one with (UI-R-013)."""
    stored(1, version_1())
    stored(1, version_1(retries=4), number=2)
    refusal = storage.can_revert(NAME, storage.newest(NAME))
    assert refusal.message == storage.NOT_UPGRADED
    body = content(signed_in, f"{MODULE}?tab=history")
    button = re.search(r'<button[^>]*id="revert-1"[^>]*>', body).group(0)
    assert 'aria-disabled="true"' in button and "data-revert" not in button
    assert 'aria-describedby="rev-revert-reason-reason"' in button
    reason = re.search(
        r'<span id="rev-revert-reason-reason" data-line-part="reason">([^<]*)</span>',
        body,
    )
    assert reason.group(1).replace("&#x27;", "'") == storage.NOT_UPGRADED
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": "2"}, headers=region("cf-region")
    )
    assert response.status_code == 409
    assert response.json() == {"error": "not_upgraded", "message": NOT_UPGRADED}
    assert storage.newest(NAME).number == 2


NOT_UPGRADED = storage.NOT_UPGRADED


def on_radio(body: str) -> str:
    """The switch's On radio."""
    return re.search(r'<input[^>]*id="switch-fake-module-on"[^>]*>', body).group(0)


def test_damaged_config_cant_be_turned_on_but_can_be_turned_off(signed_in, damaged):
    """On is unavailable with the reason storage refuses it with, before
    and after a try (nothing changes); Off always works; after a repair,
    On works and the reason goes."""
    ModuleState.objects.create(module=NAME, enabled=True)
    for url in (MODULE, "/modules/"):
        body = signed_in.get(url).content.decode()
        radio = on_radio(body)
        assert 'aria-disabled="true"' in radio and "data-cf-unavailable" in radio
        # A reason sync.js keeps (UI-R-013), so a change's wait lifting
        # never makes On available.
        assert 'data-unavailable="prerequisite"' in radio
        assert storage.DAMAGED_ON.replace("'", "&#x27;") in body
    assert storage.can_enable(NAME).message == storage.DAMAGED_ON
    off = signed_in.post(
        f"{MODULE}enabled/",
        {"on": "off", "page": "module"},
        headers=region("switch-fake-module"),
    )
    assert off.status_code == 200 and not storage.is_enabled(NAME)
    on = signed_in.post(
        f"{MODULE}enabled/",
        {"on": "on", "page": "module"},
        headers=region("switch-fake-module"),
    )
    assert on.status_code == 409
    assert on.json() == {"error": "damaged", "message": storage.DAMAGED_ON}
    assert not storage.is_enabled(NAME)
    assert not AuditRecord.objects.filter(action="module.enable").exists()
    storage.revert(NAME, damaged["sound"], actor=B, base=damaged["damaged"])
    assert storage.can_enable(NAME) is None
    assert "data-cf-unavailable" not in on_radio(signed_in.get(MODULE).content.decode())
    signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert storage.is_enabled(NAME)
