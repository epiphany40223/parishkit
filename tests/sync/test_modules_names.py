"""The current-names table (#2217; modules spec, "Current-names table"):
what it keeps, when an entity is missing, and what the pages show of it.

Everything here is made up, and nothing asks a real service: a test says
itself what one answered (``names.saw``).
"""

from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.sync.modules import names, references, registry, schema, storage
from parishkit.sync.modules.models import ConfigRevision, EntityName
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use

from .fake_module.planned import PATHS
from .test_modules_hooks import (
    ADMIN,
    GROUPS,
    LEADERS,
    MINISTRY,
    MISSING,
    PAGE,
    SOURCES,
    add,
    address,
    rule,
)
from .test_modules_table import body
from .test_modules_table import names as listed

ROOMS = "calendars"
ROOM = Use("calendar", "Room-1@example.org")

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = PATHS


@pytest.fixture
def saw(django_capture_on_commit_callbacks, caplog):
    """``names.saw`` as a caller makes it, its log records included.
    Returns what it logged, as level and words."""

    def call(kind, found, complete=False, gone=()):
        """Names given as plain text, for short."""
        caplog.clear()
        with (
            caplog.at_level("INFO", logger=names.__name__),
            django_capture_on_commit_callbacks(execute=True),
        ):
            names.saw(
                kind,
                {
                    entity: one if isinstance(one, Found) else Found(one)
                    for entity, one in found.items()
                },
                complete=complete,
                gone=gone,
            )
        return [(r.levelname, r.getMessage()) for r in caplog.records]

    return call


def row(use):
    """An entity's row."""
    return names.rows_of({use})[use]


# ---- What is kept ----------------------------------------------------------


def test_an_entity_goes_by_its_id_until_a_service_has_shown_it(saw):
    """Then by its name, wherever it is shown."""
    rule(sources=SOURCES)
    assert references.names({MINISTRY}) == {}
    assert references.name(MINISTRY) == "Ministry 4417"
    assert references.name(Use("drive_file", "1aB")) == "File 1aB"
    assert saw("ps_ministry", {4417: "Lectors"}) == []
    assert references.names({MINISTRY, LEADERS}) == {MINISTRY: "Lectors"}
    assert references.name(MINISTRY) == "Lectors"


def test_only_what_config_refers_to_is_kept(saw):
    """A service's list holds every ministry of the parish; the table keeps
    those in use, in a union, a list or a record's own field alike."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors", 12: "Ushers", 99: "Choir"}, complete=True)
    saw("google_group", {"01abc": Found("lectors@example.org", "Lectors")})
    assert list(
        EntityName.objects.order_by("kind", "key").values_list("kind", "key", "name")
    ) == [
        ("google_group", "01abc", "lectors@example.org"),
        ("ps_member_workgroup", "88", ""),
        ("ps_ministry", "12", "Ushers"),
        ("ps_ministry", "4417", "Lectors"),
    ]
    assert row(Use("google_group", "01abc")).detail == "Lectors"


def test_a_name_outlives_the_last_rule_that_used_it(signed_in, saw):
    """History still says what an earlier revision meant."""
    used = rule(sources=SOURCES)
    base = storage.record_base(GROUPS, used)
    fewer = [{"type": "ministries", "ministries": [12]}, SOURCES[1]]
    values = {"group": "01abc", "sources": fewer, "notify": ""}
    saved = storage.save_record(GROUPS, "rules", used, values, base=base, actor=ADMIN)
    saw("ps_ministry", {4417: "Readers", 12: "Ushers"})
    page = body(signed_in.get(f"{PAGE}?tab=history&compare={saved.number}"))
    assert "Readers" in page and "Ministry 4417" not in page


def test_a_revision_that_is_not_saved_keeps_no_row():
    """A refused save leaves nothing of what it referred to."""
    rule("01a")
    with pytest.raises(storage.Invalid):
        rule("01a", sources=SOURCES)
    assert set(EntityName.objects.values_list("kind", flat=True)) == {"google_group"}
    with pytest.raises(RuntimeError), transaction.atomic():
        rule("02b", sources=SOURCES)
        raise RuntimeError
    assert EntityName.objects.count() == 1


def test_every_way_to_save_config_registers_what_it_refers_to():
    """All of them go through ``storage.new_revision``."""
    manifest = registry.get(ROOMS)
    document = {"domains": [], "calendars": [{"id": "r1", "calendar": ROOM.id}]}
    storage.new_revision(
        manifest,
        document,
        RuntimeError,
        number=1,
        actor="system",
        kind="upgrade",
        collections=["calendars"],
    )
    assert ConfigRevision.objects.count() == 1
    assert row(ROOM).name == ""


def test_registering_again_changes_nothing(saw):
    """Every save registers the whole document."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    before = list(EntityName.objects.order_by("pk").values())
    names.register({MINISTRY, LEADERS})
    assert list(EntityName.objects.order_by("pk").values()) == before


def test_ids_that_name_the_same_entity_share_a_row(saw):
    """As their kind compares them: a calendar's ID whatever its case, a
    Drive file's exactly."""
    add(ROOMS, "calendars", calendar=ROOM.id)
    saw("calendar", {"room-1@EXAMPLE.org": "Parish Hall"}, complete=True)
    assert references.name(ROOM) == "Parish Hall"
    assert references.broken({ROOM}) == frozenset()
    names.register({Use("drive_file", "1aB"), Use("drive_file", "1Ab")})
    saw("drive_file", {"1aB": "Roster"})
    assert references.names({Use("drive_file", "1Ab")}) == {}


def test_an_id_of_another_type_is_refused():
    """A caller that sends ParishSoft's IDs as text would otherwise make
    every ministry look missing."""
    rule(sources=SOURCES)
    with pytest.raises(TypeError):
        names.saw("ps_ministry", {"4417": Found("Lectors")}, complete=True)
    with pytest.raises(TypeError):
        names.saw("ps_ministry", {4417: Found(None)}, complete=True)
    with pytest.raises(TypeError):
        names.saw("ps_ministry", {}, complete=False, gone=["4417"])
    assert row(MINISTRY).missing_since is None


# ---- Renames ---------------------------------------------------------------


def test_a_rename_is_logged_once_and_remembered(saw):
    """With the name before it and the time; the first name is no rename,
    and neither is the same name again."""
    rule(sources=SOURCES)
    assert saw("ps_ministry", {4417: "Lectors"}) == []
    assert row(MINISTRY).renamed_at is None
    assert saw("ps_ministry", {4417: "Lectors"}) == []
    renamed = [("INFO", "Ministry 4417 renamed 'Lectors' to 'Readers'.")]
    assert saw("ps_ministry", {4417: "Readers"}) == renamed
    assert saw("ps_ministry", {4417: "Readers"}) == []
    held = row(MINISTRY)
    assert (held.name, held.previous_name) == ("Readers", "Lectors")
    assert timezone.now() - held.renamed_at < timedelta(minutes=1)


def test_a_rename_undone_is_not_logged(caplog):
    """The log says only what is stored."""
    rule(sources=SOURCES)
    names.saw("ps_ministry", {4417: Found("Lectors")}, complete=False)
    with (
        caplog.at_level("INFO", logger=names.__name__),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        names.saw("ps_ministry", {4417: Found("Readers")}, complete=False)
        raise RuntimeError
    assert references.name(MINISTRY) == "Lectors"
    assert caplog.records == []


def test_a_name_is_one_short_line(saw):
    """It comes from outside: a line break would forge a line of the log."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    logged = saw("ps_ministry", {4417: " Read\ners\x1b[31m\u202e  now " + "x" * 900})
    assert references.name(MINISTRY).startswith("Read ers [31m now x")
    assert len(references.name(MINISTRY)) == names.MAX_NAME
    assert "\n" not in logged[0][1] and "\x1b" not in logged[0][1]


def test_an_empty_name_replaces_none(saw):
    """The entity was seen, but the service doesn't say what it is called."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"}, gone=[])
    assert saw("ps_ministry", {4417: " "}) == []
    assert references.name(MINISTRY) == "Lectors"
    assert row(MINISTRY).previous_name == ""


# ---- Missing ---------------------------------------------------------------


def test_an_entity_left_out_of_a_complete_list_is_missing(saw):
    """It keeps its last name and the time it was last seen. What is logged
    never says that it was deleted, which Sync can't know."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors", 12: "Ushers"}, complete=True)
    seen = row(MINISTRY).seen_at
    assert saw("ps_ministry", {12: "Ushers"}, complete=True) == [
        (
            "WARNING",
            "Ministry 4417 ('Lectors') is no longer found in ParishSoft, or no "
            "longer shared with Sync's account.",
        )
    ]
    held = row(MINISTRY)
    assert (held.name, held.seen_at) == ("Lectors", seen)
    assert references.broken({MINISTRY, Use("ps_ministry", 12)}) == {MINISTRY}
    since = held.missing_since
    assert saw("ps_ministry", {12: "Ushers"}, complete=True) == []
    assert row(MINISTRY).missing_since == since


def test_it_is_missing_when_the_service_has_no_such_id(saw):
    """Asked for alone, as a calendar that isn't on the account's list."""
    add(ROOMS, "calendars", calendar=ROOM.id)
    logged = saw("calendar", {}, gone=[ROOM.id])
    assert logged[0][1].startswith("Calendar room-1@example.org is no longer found")
    assert references.broken({ROOM}) == {ROOM}


@pytest.mark.parametrize(
    ("found", "complete"),
    [({12: "Ushers"}, False), ({}, True), ({}, False)],
    ids=["part of a list", "an empty list", "nothing"],
)
def test_nothing_else_makes_an_entity_missing(saw, found, complete):
    """An answer cut short, and an empty one, which is likelier a fault
    than a parish without a ministry."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    assert saw("ps_ministry", found, complete=complete) == []
    assert references.broken({MINISTRY}) == frozenset()


def test_a_list_says_nothing_of_another_kind(saw):
    """A ministry and a workgroup may have the same ID."""
    rule(sources=[{"type": "ministries", "ministries": [88]}, SOURCES[1]])
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    assert references.broken({LEADERS, Use("ps_ministry", 88)}) == {
        Use("ps_ministry", 88)
    }


def test_an_entity_found_again_is_no_longer_missing(saw):
    """Shared again, or restored; a new name is a rename as well."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    saw("ps_ministry", {}, gone=[4417])
    assert saw("ps_ministry", {4417: "Readers"}, gone=[4417]) == [
        ("INFO", "Ministry 4417 ('Lectors') is found again."),
        ("INFO", "Ministry 4417 renamed 'Lectors' to 'Readers'."),
    ]
    assert references.broken({MINISTRY}) == frozenset()


# ---- On the pages ----------------------------------------------------------


def test_the_pages_say_nothing_of_broken_rules_until_a_service_answered(signed_in):
    """Rather than that nothing is broken."""
    assert references.broken({MINISTRY}) is None
    rule(sources=SOURCES)
    html = body(signed_in.get(f"{PAGE}?status=broken"))
    assert 'value="broken"' not in html and "ct-broken-rules" not in html
    assert listed(html) == ["Google Group 01abc"]


def test_a_broken_rule_is_marked_with_the_last_name(signed_in, saw):
    """In the table, where the name sorts and labels too."""
    used = rule(sources=SOURCES)
    saw("google_group", {"01abc": Found("lectors@example.org")}, complete=True)
    saw("ps_ministry", {4417: "Lectors", 12: "Ushers"}, complete=True)
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    html = body(signed_in.get(f"{PAGE}?status=broken"))
    assert listed(html) == ["lectors@example.org"]
    assert f"Lectors {MISSING}" in html and "1 rule uses something" in html
    assert ">Lectors; Ushers</p>" in body(signed_in.get(address(used)))


def test_deleting_the_last_broken_rule_is_not_forgetting(signed_in, saw):
    """The notice stays, to say that none is left: what the records could
    use was checked, though none uses any of it now."""
    used = rule(sources=SOURCES)
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    assert "1 rule uses something" in body(signed_in.get(PAGE))
    base = storage.record_base(GROUPS, used)
    storage.delete_records(GROUPS, "rules", {used: base}, actor=ADMIN)
    html = body(signed_in.get(PAGE))
    assert "No rule uses anything that Sync can no longer find." in html


def test_a_missing_reference_stops_no_save(saw):
    """Nothing is looked up when config is saved; the run fails instead."""
    used = rule(sources=SOURCES)
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    base = storage.record_base(GROUPS, used)
    values = {"group": "01abc", "sources": SOURCES, "notify": "a@example.org"}
    saved = storage.save_record(GROUPS, "rules", used, values, base=base, actor=ADMIN)
    assert saved is not None
    assert MINISTRY in schema.references_in(saved.document, registry.tree(GROUPS))


def test_a_page_asks_as_often_however_many_names_it_shows(signed_in, saw):
    """One question for the names and two for what is missing."""
    rule(sources=SOURCES)
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    signed_in.get(PAGE)  # whatever a first page looks up once
    with CaptureQueriesContext(connection) as few:
        signed_in.get(PAGE)
    for number in range(20):
        ministries = {"type": "ministries", "ministries": [number + 1]}
        rule(f"more-{number}", sources=[ministries])
    with CaptureQueriesContext(connection) as many:
        signed_in.get(PAGE)
    assert len(many) == len(few)
    asked = [q["sql"] for q in many if "sync_modules_entityname" in q["sql"]]
    assert len(asked) == 3


def test_a_name_from_outside_is_escaped(signed_in, saw):
    """It is anything a person typed into ParishSoft."""
    rule(sources=SOURCES)
    saw("google_group", {"01abc": "<script>alert(1)</script>"}, complete=True)
    html = body(signed_in.get(PAGE))
    assert "&lt;script&gt;alert(1)" in html and "<script>alert(1)" not in html
