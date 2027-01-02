"""The current-names table (#2217; modules spec, "Current-names table"):
what it keeps, when an entity is missing, and what the pages show of it.

Everything here is made up, and nothing asks a real service: a test says
itself what one answered (``names.saw``).
"""

import re
from datetime import datetime, timedelta

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.sync.modules import (
    lookups,
    names,
    references,
    registry,
    schema,
    storage,
)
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

    def call(kind, found, complete=False, gone=(), asked=None):
        """Names given as plain text, for short, and asked for just now."""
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
                asked=asked or timezone.now(),
                complete=complete,
                gone=gone,
            )
        # Without the message to the administrators (test_modules_missing.py).
        own = [each for each in caplog.records if each.name == names.__name__]
        return [(r.levelname, r.getMessage()) for r in own]

    return call


def row(use):
    """An entity's row."""
    return names.rows_of({use})[use]


def missing(*uses):
    """Which of ``uses`` are missing."""
    return references.broken(uses).missing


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
    assert references.broken({ROOM})[:2] == (set(), set())
    names.register({Use("drive_file", "1aB"), Use("drive_file", "1Ab")})
    saw("drive_file", {"1aB": "Roster"})
    assert references.names({Use("drive_file", "1Ab")}) == {}


def test_an_id_of_another_type_is_refused():
    """A caller that sends ParishSoft's IDs as text would otherwise make
    every ministry look missing."""
    rule(sources=SOURCES)
    for found, gone in (
        ({"4417": Found("Lectors")}, []),
        ({4417: Found(None)}, []),
        ({}, ["4417"]),
    ):
        with pytest.raises(TypeError, match="must be"):
            names.saw(
                "ps_ministry", found, asked=timezone.now(), complete=True, gone=gone
            )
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
    at = timezone.now()
    assert saw("ps_ministry", {4417: "Readers"}, asked=at) == renamed
    assert saw("ps_ministry", {4417: "Readers"}) == []
    held = row(MINISTRY)
    assert (held.name, held.previous_name) == ("Readers", "Lectors")
    assert held.renamed_at == at


def test_a_rename_undone_is_not_logged(saw, caplog):
    """The log says only what is stored."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    later = timezone.now()
    with (
        caplog.at_level("INFO", logger=names.__name__),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        names.saw("ps_ministry", {4417: Found("Readers")}, asked=later, complete=False)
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
    assert missing(MINISTRY, Use("ps_ministry", 12)) == {MINISTRY}
    since = held.missing_since
    assert saw("ps_ministry", {12: "Ushers"}, complete=True) == []
    assert row(MINISTRY).missing_since == since


def test_it_is_missing_when_the_service_has_no_such_id(saw):
    """Asked for alone, as a calendar that isn't on the account's list."""
    add(ROOMS, "calendars", calendar=ROOM.id)
    logged = saw("calendar", {}, gone=[ROOM.id])
    assert logged[0][1].startswith("Calendar room-1@example.org is no longer found")
    assert missing(ROOM) == {ROOM}


def test_an_id_is_logged_on_one_line(saw):
    """Config may hold any text as an ID: a line break in it would forge a
    line of the log."""
    forged = Use("drive_file", "1a\nB")
    names.register({forged})
    saw("drive_file", {"1a\nB": "Roster"})
    assert saw("drive_file", {"1a\nB": "Rota"}) == [
        ("INFO", "File 1a B renamed 'Roster' to 'Rota'.")
    ]
    assert saw("drive_file", {}, gone=["1a\nB"])[0][1].startswith("File 1a B ('Rota')")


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
    assert missing(MINISTRY) == set()


def test_a_list_says_nothing_of_another_kind(saw):
    """A ministry and a workgroup may have the same ID."""
    rule(sources=[{"type": "ministries", "ministries": [88]}, SOURCES[1]])
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    assert missing(LEADERS, Use("ps_ministry", 88)) == {Use("ps_ministry", 88)}


def test_an_entity_found_again_is_no_longer_missing(saw):
    """Shared again, or restored; a new name is a rename as well."""
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"})
    saw("ps_ministry", {}, gone=[4417])
    assert saw("ps_ministry", {4417: "Readers"}, gone=[4417]) == [
        ("INFO", "Ministry 4417 ('Lectors') is found again."),
        ("INFO", "Ministry 4417 renamed 'Lectors' to 'Readers'."),
    ]
    assert missing(MINISTRY) == set()
    saw("ps_ministry", {}, gone=[4417])
    assert saw("ps_ministry", {4417: "Readers"}) == [
        ("INFO", "Ministry 4417 ('Readers') is found again.")
    ]
    assert missing(MINISTRY) == set()


def test_a_second_line_alone_can_change(saw):
    """A group keeps its address when its name changes; that isn't a
    rename."""
    rule()
    group = Use("google_group", "01abc")
    saw("google_group", {"01abc": Found("lectors@example.org", "Lectors")})
    assert saw("google_group", {"01abc": Found("lectors@example.org", "All")}) == []
    assert row(group).detail == "All"


# ---- Answers that overtake each other --------------------------------------


def ago(minutes):
    """A time so many minutes ago."""
    return timezone.now() - timedelta(minutes=minutes)


def aged(use, minutes):
    """Have an entity's row made so many minutes ago."""
    EntityName.objects.filter(pk=row(use).pk).update(registered_at=ago(minutes))


def test_a_list_older_than_the_rule_makes_nothing_missing(saw):
    """A download reads the list, a ministry is made and put in a rule, and
    only then the download stores its list. What is missing by then stays
    unchecked, not broken."""
    before = ago(1)
    rule(sources=SOURCES)
    assert saw("ps_ministry", {12: "Ushers"}, complete=True, asked=before) == []
    assert saw("ps_ministry", {}, gone=[4417], asked=before) == []
    unregistered = Use("ps_ministry", 13)  # no row: not checked either
    held = references.broken({MINISTRY, Use("ps_ministry", 12), unregistered})
    assert held[:3] == (set(), {MINISTRY, unregistered}, before)
    saw("ps_ministry", {12: "Ushers"}, complete=True)
    assert missing(MINISTRY) == {MINISTRY}


def test_an_older_answer_changes_nothing_about_a_newer_one(saw):
    """Whether it lacks the entity, has its old name, or has it back."""
    rule(sources=SOURCES)
    aged(MINISTRY, 60)
    saw("ps_ministry", {4417: "Readers"}, asked=ago(10))
    before = EntityName.objects.filter(pk=row(MINISTRY).pk).values().get()
    assert saw("ps_ministry", {12: "Ushers"}, complete=True, asked=ago(20)) == []
    assert saw("ps_ministry", {4417: "Lectors"}, asked=ago(20)) == []
    assert EntityName.objects.filter(pk=before["id"]).values().get() == before
    saw("ps_ministry", {}, gone=[4417], asked=ago(8))
    # Missing since then, and still at the last answer.
    saw("ps_ministry", {}, gone=[4417], asked=ago(2))
    assert saw("ps_ministry", {4417: "Readers"}, asked=ago(5)) == []
    assert missing(MINISTRY) == {MINISTRY}
    assert row(MINISTRY).missing_since < ago(7)


def test_an_older_answer_fills_an_empty_name_and_nothing_else(saw):
    """The newer one said only that the entity is missing."""
    rule(sources=SOURCES)
    aged(MINISTRY, 60)
    saw("ps_ministry", {}, gone=[4417], asked=ago(5))
    before = EntityName.objects.filter(pk=row(MINISTRY).pk).values().get()
    older = {4417: Found("Lectors", "Sundays")}
    assert saw("ps_ministry", older, asked=ago(10)) == []
    after = EntityName.objects.filter(pk=before["id"]).values().get()
    assert after == {**before, "name": "Lectors"}


def test_a_time_that_has_not_come_yet_is_ignored(saw):
    """The server's clock was ahead, and was put back: what it stored then
    keeps no answer out."""
    rule(sources=SOURCES)
    ahead = ago(-60)
    times = {"registered_at": ahead, "answered_at": ahead}
    held = EntityName.objects.filter(pk=row(MINISTRY).pk)
    held.update(**times)
    assert references.broken({MINISTRY}).as_of is None
    saw("ps_ministry", {}, gone=[4417])
    assert missing(MINISTRY) == {MINISTRY}
    held.update(**times)
    saw("ps_ministry", {4417: "Lectors"})
    assert missing(MINISTRY) == set()


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        (timezone.now() + timedelta(days=1), "is in the future"),
        (datetime(2026, 12, 31, 12, 0), "needs a time zone"),
    ],
)
def test_a_time_asked_that_cannot_be_is_refused(asked, why):
    """It would keep out every later answer, or can't be compared."""
    with pytest.raises(ValueError, match=why):
        names.saw("ps_ministry", {}, asked=asked, complete=False)


def test_a_name_older_than_the_rule_is_kept(saw):
    """A save takes the names of what was picked from the list the picker
    showed, which is older than the rule; nothing newer is known."""
    listed_at = ago(3)
    rule(sources=SOURCES)
    saw("ps_ministry", {4417: "Lectors"}, asked=listed_at)
    assert references.name(MINISTRY) == "Lectors"
    assert row(MINISTRY).seen_at == listed_at
    # A list between the two can still be older than the rule.
    saw("ps_ministry", {12: "Ushers"}, complete=True, asked=ago(1))
    assert missing(MINISTRY) == set()


@pytest.mark.parametrize("first", ["seen", "missing"])
def test_of_two_answers_of_the_same_time_the_one_that_shows_it_wins(saw, first):
    """In whichever order they are stored."""
    rule(sources=SOURCES)
    aged(MINISTRY, 60)
    at = ago(5)
    answers = [({4417: "Lectors"}, []), ({}, [4417])]
    for found, lost in answers if first == "seen" else reversed(answers):
        saw("ps_ministry", found, gone=lost, asked=at)
    assert missing(MINISTRY) == set()
    assert references.name(MINISTRY) == "Lectors"


def test_what_did_not_change_is_written_in_one_query(saw):
    """Under the write lock: a list of thousands mostly says what the last
    one did."""
    many = {number: f"Ministry {number}" for number in range(1, 301)}
    names.register({Use("ps_ministry", number) for number in many})
    saw("ps_ministry", many, complete=True)
    at = timezone.now()
    with CaptureQueriesContext(connection) as asked:
        saw("ps_ministry", {**many, 7: "Choir"}, complete=True, asked=at)
    updates = [q["sql"] for q in asked if q["sql"].startswith("UPDATE")]
    assert len(updates) == 2
    assert EntityName.objects.filter(seen_at=at, answered_at=at).count() == 300


# ---- On the pages ----------------------------------------------------------


def test_the_pages_say_nothing_of_broken_rules_until_a_service_answered(
    signed_in, monkeypatch
):
    """Rather than that nothing is broken, where none can be asked."""
    monkeypatch.setattr(lookups, "READERS", {})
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
    assert f"{MISSING} Lectors." in html
    assert "1 rule uses something that Sync can no longer find." in html
    html = body(signed_in.get(address(used)))
    chips = re.findall(r'picker-chip(-missing)?" data-picker-chip="(\d+)"', html)
    assert chips == [("-missing", "4417"), ("", "12"), ("", "88")]


def test_no_rule_is_called_sound_before_everything_was_checked(signed_in, saw):
    """Ministries were listed, but not yet the workgroups, nor the group."""
    rule(sources=SOURCES)
    rule("02b", sources=[SOURCES[0]])
    saw("ps_ministry", {4417: "Lectors", 12: "Ushers"}, complete=True)
    unchecked = "2 rules use something that Sync hasn't checked yet."
    html = body(signed_in.get(f"{PAGE}?status=broken"))
    assert f"<p>{unchecked}</p>" in html and "can no longer find" not in html
    assert "No rules are known to be broken" in html
    assert "notice-success" not in html
    assert f"2 rules in all. {unchecked}" in html
    assert "As of" not in html
    oldest = ago(90)
    groups = {"01abc": "a@example.org", "02b": "b@example.org"}
    saw("google_group", groups, asked=oldest)
    html = body(signed_in.get(PAGE))
    assert "1 rule uses something that Sync hasn't checked yet." in html
    saw("ps_member_workgroup", {88: "Leaders"})
    html = body(signed_in.get(PAGE))
    assert "No rule uses anything that Sync can no longer find." in html
    assert "notice-success" in html
    assert f'As of <time datetime="{oldest.isoformat()}" data-local-time=' in html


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
