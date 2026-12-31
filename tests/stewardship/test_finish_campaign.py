"""Finish the campaign (#527): its rows, states, sentence and words.

Pure tests on hand-made counts: which count each row takes, the state it
gives, a count that could not be read, and the page's own template. That each
count equals its linked page's is proved on real data in
database/test_finish_campaign_postgresql.py.
"""

import contextlib
import logging
import re
from collections import Counter
from datetime import UTC, date, datetime
from html import unescape
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django.template import Context
from django.template.loader import get_template
from django.template.loader_tags import BlockNode

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts import finish_campaign as finish
from parishkit.stewardship.accounts import review_work
from parishkit.stewardship.campaigns import read_guards
from parishkit.stewardship.observability import SHAPING_STEPS
from parishkit.stewardship.pipeline import Stage, Stream
from parishkit.stewardship.reports import renewals, response_dashboard
from parishkit.stewardship.reports.archive_exports import LATE_TODAY, ArchiveOffer
from parishkit.stewardship.web.review_worklist import NOT_SEEN

WHEN = datetime(2054, 11, 3, 15, 30, tzinfo=UTC)
ARCHIVE = {"answered": True, "at": WHEN, "by": None, "changed": False, "offer": None}
AVAILABLE = ArchiveOffer(None, final=True)
# No final file was downloaded, and one is ready.
MISSING = ARCHIVE | {"at": None, "offer": AVAILABLE}
# Everything settled but what only a person can judge.
FACTS = {
    "mismatched": WHEN,
    "changed_pledges": 0,
    "held": {"held": 0, "queued": 0, "undecided": 0},
    "uncertain": {"count": 0, "mode": "production"},
    "reports": 0,
    "archive": ARCHIVE,
    "lists": frozenset(),
    "backup": {
        "problem": None,
        "kind": "uploaded",
        "message": "The newest backup was copied to Google Drive.",
        "at": WHEN,
    },
    "setup_file": {
        "at": WHEN,
        "by": None,
        "changed": False,
        "no_room": [],
        "missing": [],
        "lost": 0,
        "unused": 0,
        "people": 0,
        "notices": [],
    },
    "renewals": {
        "count": 0,
        "ended": 0,
        "ends": None,
        "undecided": 0,
        "others": {"count": 0, "before": date(2055, 12, 31)},
    },
}
STARTING = FACTS["setup_file"]
HELD = FACTS["held"] | {"held": 4}
NONE_TO_RENEW = FACTS["renewals"]
RENEW = NONE_TO_RENEW | {"count": 45, "ends": date(2055, 1, 31)}
# The rows that say Look with nothing counted: the page can't be sure.
NEVER_SURE = {"mismatched", "archive", "lists", "backup", "setup_file"}
KEYS = [
    ["renewals", "review", "accepted", "mismatched"],
    ["held", "uncertain", "reports"],
    ["archive", "lists", "backup", "setup_file"],
]


def chrome(greyed=None, census=None):
    """The Admin chrome's menu, every review stage of the menu's at zero.

    ``greyed`` maps an entry to the menu's reason; ``census`` is the count by
    stage of the census changes.
    """
    greyed = greyed or {}
    items = [
        navigation.MenuItem(
            "reports",
            entry.name,
            str(navigation.PAGES[entry.name].label),
            None if entry.name in greyed else f"/{entry.name}/",
            greyed.get(entry.name),
        )
        for entry in navigation.MENU
    ]
    stages = {"census_changes": census or {}}
    return {
        "admin": True,
        "entries": {item.name: item for item in items},
        "sections": [
            {
                "items": [
                    {
                        "name": item.name,
                        "stages": stages.get(item.name, {}) if item.url else None,
                    }
                    for item in items
                ]
            }
        ],
    }


def review(**streams):
    """This module's counts by stage for an Administrator, zero unless given."""
    counts = {view.stream: {} for view in review_work.STREAMS}
    counts |= {Stream(name): value for name, value in streams.items()}
    return {"counts": counts | {"leader": None}}


def rows(menu=None, counts=None, **facts):
    """The page's rows by key."""
    found = finish.checklist(
        chrome() if menu is None else menu, counts or review(), FACTS | facts
    )
    return {row.key: row for group in found.groups for row in group.rows}


def sentence(menu=None, counts=None, **facts):
    """The page's first sentence."""
    menu = chrome() if menu is None else menu
    return finish.checklist(menu, counts or review(), FACTS | facts).sentence


def test_the_groups_and_rows_run_in_the_decided_order():
    """Three groups in the order of the work, each row always there."""
    found = finish.checklist(chrome(), review(), FACTS)
    assert [[row.key for row in group.rows] for group in found.groups] == KEYS
    assert [group.title for group in found.groups] == [
        "Finish the answers",
        "Finish the mail",
        "Keep a copy",
    ]


def test_every_stage_that_waits_is_in_exactly_one_row():
    """No worklist stage is left out or counted in two rows; the rest are over."""
    placed = [*finish.TO_REVIEW, *finish.ACCEPTED, *finish.MISMATCHED]
    assert len(placed) == len(set(placed))
    offered = {str(stage) for view in review_work.STREAMS for stage in view.stages}
    assert offered <= set(placed)


def test_a_settled_campaign_is_done_but_for_what_nobody_can_be_sure_of():
    """Zero everywhere: Done, but the rows that a person has to look at."""
    found = rows()
    assert {key: row.state for key, row in found.items()} == {
        key: "look" if key in NEVER_SURE else "done" for group in KEYS for key in group
    }
    assert sentence() == (
        "No row is marked To do. Look at each row marked Look before the "
        "site is taken down."
    )


@pytest.mark.parametrize(
    ("counts", "key", "state"),
    [
        ({"financial": {Stage.CONFLICT.value: 1}}, "review", "todo"),
        ({"census": {Stage.TO_ENTER_BY_HAND.value: 3}}, "accepted", "todo"),
        ({"financial": {Stage.TO_ENTER_BY_HAND.value: 1}}, "accepted", "todo"),
        ({"financial": {NOT_SEEN: 2}}, "mismatched", "look"),
        ({"financial": {Stage.ENTERED_INCORRECTLY.value: 2}}, "mismatched", "look"),
    ],
)
def test_a_review_count_lands_in_its_row_alone(counts, key, state):
    """Each stage's count is in one row, on the link to its own worklist."""
    found = rows(counts=review(**counts))
    ((_stream, value),) = counts.items()
    ((_stage, count),) = value.items()
    assert found[key].state == state
    assert [part.count for part in found[key].parts if part.count] == [count]
    settled = {"review": "done", "accepted": "done", "mismatched": "look"}
    del settled[key]
    assert {other: found[other].state for other in settled} == settled


@pytest.mark.parametrize("count", [0, 3])
def test_the_pledges_changed_since_confirmed_are_counted_and_linked(count):
    """On the row that doesn't match, zero included (UI-R-011, #4459), and Could not
    check without a number. Nothing for a campaign without pledges."""
    row = rows(changed_pledges=count)["mismatched"]
    part = row.parts[-1]
    assert (part.label, part.url, part.count) == (
        "Pledges: Confirmed, amount changed",
        "/pledges_to_enter/?stage=amount_changed",
        count,
    )
    assert not row.unread
    # Not read is never "none" (#4459): the row and the page's sentence say so.
    unread = rows(changed_pledges=None)["mismatched"]
    assert unread.state == finish.UNKNOWN and unread.parts[-1].unread
    assert "1 thing could not be checked." in sentence(changed_pledges=None)
    menu = chrome({"pledges_to_enter": navigation.FINANCIAL_MISSING})
    left_out = rows(menu, changed_pledges=None)["mismatched"]
    assert not any("Pledges" in part.label for part in left_out.parts)
    assert not left_out.unread


@pytest.mark.parametrize("on", [True, False])
def test_the_links_stay_whatever_is_counted_or_switched_on(settings, on):
    """The same links with and without a count, also while the ParishSoft
    update is off, when Home drops Ready to update at zero (#3713), so that
    reading the page again moves nothing (UI-R-011)."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = on
    ready = review(census={Stage.READY_TO_UPDATE.value: 1})
    links = [[part.label for part in row.parts] for row in rows().values()]
    assert "Census changes: Ready to update" in links[2]
    counted = rows(counts=ready)
    assert [[part.label for part in row.parts] for row in counted.values()] == links


def test_a_census_change_still_being_sent_is_to_do():
    """Updating is on no card, but the change is not in ParishSoft yet."""
    row = rows(chrome(census={Stage.UPDATING.value: 2}))["accepted"]
    ((label, url),) = [(part.label, part.url) for part in row.parts if part.count]
    assert row.state == "todo"
    assert (label, url) == (
        "Census changes: Updating",
        f"/census_changes/?stage={Stage.UPDATING.value}",
    )


def test_mail_and_renewals_follow_their_counts():
    """Unsent email is To do; the rest are Look, linked where they are listed."""
    found = rows(
        held=HELD,
        uncertain={"count": 2, "mode": "production"},
        reports=1,
        renewals=RENEW,
    )
    assert (found["held"].state, found["held"].parts[0].count) == ("todo", 4)
    assert (found["uncertain"].state, found["uncertain"].parts[0].count) == ("look", 2)
    assert found["uncertain"].parts[0].url == (
        "/deliveries/?state=needs_attention&mode=production"
    )
    assert (found["reports"].state, found["reports"].parts[0].count) == ("look", 1)
    assert (found["renewals"].state, found["renewals"].parts[0].count) == ("look", 45)
    start = "Start with the rows marked To do."
    assert sentence(held=HELD) == (
        f"1 thing is left before this site can be taken down. {start}"
    )
    assert sentence(held=HELD, archive=MISSING) == (
        f"2 things are left before this site can be taken down. {start}"
    )


def test_the_sentence_starts_with_the_memberships_while_any_waits():
    """Their row is at Look, but it alone has a deadline, so the sentence never
    sends anybody to the other rows first."""
    assert sentence(held=HELD, renewals=RENEW) == (
        "1 thing is left before this site can be taken down. "
        "Start with Memberships to renew, then do the rows marked To do."
    )
    assert sentence(renewals=RENEW) == (
        "No row is marked To do. Start with Memberships to renew, then look at "
        "the other rows marked Look before the site is taken down."
    )


@pytest.mark.parametrize(
    ("renewals", "words"),
    [
        (
            RENEW,
            "The earliest ends on January 31, 2055. Do this first, before that date.",
        ),
        (
            RENEW | {"ended": 5},
            "5 have already ended. The next ends on January 31, 2055. "
            "Do this first, before that date.",
        ),
        (
            {"count": 1, "ended": 1, "ends": None, "undecided": 0},
            "1 has already ended. Do this first.",
        ),
        (NONE_TO_RENEW, ""),
        (NONE_TO_RENEW | {"undecided": 2}, "Do this first."),
    ],
)
def test_the_memberships_say_how_many_have_ended(renewals, words):
    """Those that ParishSoft no longer sends have no date, so the line counts
    them, and the date is the next one, never the earliest of all."""
    row = drawn(renewals=renewals).split('data-finish-row="renewals"')[1]
    line = re.search(r'<p class="finish-line[^>]*>(.*?)</p>', row, re.S)[1]
    assert " ".join(line.split()) == words


@pytest.mark.parametrize(
    ("now", "ended", "ends"),
    [
        (datetime(2055, 1, 5, 12, tzinfo=UTC), 1, date(2055, 1, 31)),
        # The last day still counts, until it is over in the campaign's time
        # zone: New York is five hours behind (#4460).
        (datetime(2055, 2, 1, 4, 59, tzinfo=UTC), 1, date(2055, 1, 31)),
        (datetime(2055, 2, 1, 5, tzinfo=UTC), 2, date(2055, 2, 28)),
        (datetime(2055, 3, 1, 5, tzinfo=UTC), 3, None),
    ],
)
def test_an_ended_membership_is_counted_apart_from_the_next_end(
    monkeypatch, now, ended, ends
):
    """Of the rows To renew: how many, how many ParishSoft no longer sends or
    whose date has passed, and the earliest date of the others, never a day
    that is over. A renewed row is in none of them."""

    def row(status, end):
        """One row of Memberships to renew; no ``end`` is one that ended."""
        return {
            "status": status,
            "end_date": end,
            "in_parishsoft": end is not None,
        }

    listed = [
        row(renewals.TO_RENEW, None),
        row(renewals.TO_RENEW, date(2055, 2, 28)),
        row(renewals.TO_RENEW, date(2055, 1, 31)),
        row(renewals.RENEWED, date(2054, 1, 1)),
        row(renewals.LEAVE_TO_REVIEW, date(2054, 1, 1)),
    ]
    monkeypatch.setattr(renewals, "read_rows", lambda *_: (listed, [], WHEN))
    monkeypatch.setattr(response_dashboard, "counted_now", lambda *_: None)
    monkeypatch.setattr(
        read_guards, "CampaignReadGuard", lambda *_, **__: contextlib.nullcontext()
    )
    monkeypatch.setattr(finish, "connection", SimpleNamespace(in_atomic_block=False))
    campaign = SimpleNamespace(
        pk=None, active_configuration=SimpleNamespace(timezone="America/New_York")
    )
    assert finish.read_renewals(campaign, now) == {
        "count": 3,
        "ended": ended,
        "ends": ends,
        "undecided": 1,
        # The patched reading fills in no snapshot, so it found none.
        "others": {"count": 0, "before": None},
    }


@pytest.mark.parametrize(
    ("others", "words", "linked"),
    [
        (
            {"count": 1203, "before": date(2055, 12, 31)},
            "1,203 more memberships end before December 31, 2055 and aren't on "
            "that list. Export them",
            True,
        ),
        (
            {"count": 1, "before": date(2055, 12, 31)},
            "1 more membership ends before December 31, 2055 and isn't on that "
            "list. Export them",
            True,
        ),
        (
            {"count": 0, "before": date(2055, 12, 31)},
            "No other membership ends before December 31, 2055.",
            False,
        ),
        (
            None,
            "How many other memberships end could not be checked.",
            False,
        ),
    ],
)
def test_the_memberships_not_on_the_list_are_only_information(others, words, linked):
    """However many end without a row, or if that could not be read, the row
    stays Done and nothing is counted as left (#4462)."""
    facts = NONE_TO_RENEW | {"others": others}
    assert rows(renewals=facts)["renewals"].state == "done"
    assert sentence(renewals=facts) == sentence()
    row = drawn(renewals=facts).split('data-finish-row="renewals"')[1]
    line = re.search(r"<p [^>]*data-finish-others>(.*?)</p>", row, re.S)[1]
    shown = unescape(re.sub(r"<[^>]+>", "", line))
    assert " ".join(shown.split()) == words
    assert (
        'href="/admin/reports/memberships-to-renew/#other-memberships"' in line
    ) == linked


def test_a_leave_to_decide_keeps_the_memberships_at_look():
    """An entered leave the Family took back is in no other count (#4029)."""
    row = rows(renewals=NONE_TO_RENEW | {"undecided": 2})["renewals"]
    assert row.state == "look"
    [part] = [part for part in row.parts if part.count]
    assert (part.label, part.count) == ("Memberships to renew: Leave to review", 2)
    assert part.url.endswith("?status=leave_to_review")


@pytest.mark.parametrize(
    ("part", "page"),
    [
        ("held", "delivery_control"),
        ("queued", "mail_queue"),
        ("undecided", "held_emails"),
    ],
)
def test_every_kind_of_unsent_email_is_to_do(part, page):
    """Held by a pause, waiting in the queue or undecided since a restore."""
    row = rows(held=FACTS["held"] | {part: 1})["held"]
    assert row.state == "todo"
    assert [found.label for found in row.parts if found.count] == [
        str(navigation.PAGES[page].label)
    ]


@pytest.mark.parametrize(
    ("archive", "state", "words"),
    [
        (ARCHIVE, "look", "Keep it in the parish"),
        (MISSING, "todo", "Not downloaded yet."),
        (MISSING | {"offer": ArchiveOffer(LATE_TODAY)}, "todo", "Available tomorrow"),
        (
            ARCHIVE | {"changed": True, "offer": AVAILABLE},
            "todo",
            "came after the last download. Download it again.",
        ),
        (
            ARCHIVE | {"changed": True, "offer": ArchiveOffer(LATE_TODAY)},
            "todo",
            "came after the last download. Available tomorrow",
        ),
        ({"answered": False}, "done", "No Family answered, so there is no file."),
    ],
)
def test_the_archive_says_whether_a_new_file_is_needed(archive, state, words):
    """To do until a file that is up to date was downloaded; then Look."""
    assert rows(archive=archive)["archive"].state == state
    row = drawn(archive=archive).split('data-finish-row="archive"')[1]
    assert words in row.split('data-finish-row="lists"')[0]


def test_the_lists_open_whole_and_are_never_to_do():
    """Each at every stage, uncounted, whatever else is left (#4244): nobody can
    tick the row, so it never adds to what is left."""
    every = rows(archive=MISSING, held=HELD)
    row = every["lists"]
    assert (row.state, row.unread) == ("look", False)
    assert [(part.label, part.url) for part in row.parts] == [
        ("Census changes: Every stage", "/census_changes/?stage=all"),
        ("Ministry requests: Every stage", "/ministry_report/?stage=all"),
        ("Pledges: Every stage", "/pledges_to_enter/?stage=all"),
        ("Additional information: History", "/information_queue/?stage=history"),
        ("Limitations: Every stage", "/limitations_report/?stage=all"),
        ("Answers to your questions", "/question_answers/"),
        ("Memberships to renew: Every status", "/memberships_to_renew/?status=all"),
        ("Campaign Family directory", "/family_directory/?responses=yes"),
    ]
    # No other link of the page has one of these names.
    names = Counter(part.label for each in every.values() for part in each.parts)
    assert [part.label for part in row.parts if names[part.label] > 1] == []
    assert not any(part.counted for part in row.parts)
    # Every review list there is, so a new one can't be forgotten.
    assert set(navigation.REVIEW_STREAMS) < {name for name, *_ in finish.LISTS}


def test_only_the_lists_that_the_campaign_uses_are_linked():
    """A module that is off, no question of its own, nothing asked in a box."""
    menu = chrome(
        {
            "pledges_to_enter": navigation.FINANCIAL_MISSING,
            "ministry_report": navigation.MINISTRY_MISSING,
            "memberships_to_renew": navigation.MINISTRY_MISSING,
        }
    )
    del menu["entries"]["question_answers"]
    found = rows(menu, lists=frozenset({"limitations_report"}))["lists"]
    assert [part.url.split("/")[1] for part in found.parts] == [
        "census_changes",
        "information_queue",
        "family_directory",
    ]


@pytest.mark.parametrize(
    ("modules", "off", "information", "unasked"),
    [
        (["census", "financial", "ministry"], (), True, set()),
        (["census"], (), False, {"information_queue"}),
        # A box whose module is off isn't on the form, switched off or not.
        (["census"], ("cannot_attend",), True, {"limitations_report"}),
        (["census", "ministry"], ("cannot_attend",), True, set()),
        (
            ["financial", "ministry"],
            ("cannot_attend", "cannot_give", "cannot_serve"),
            False,
            {"information_queue", "limitations_report"},
        ),
    ],
)
def test_a_list_nobody_was_asked_for_is_known(modules, off, information, unasked):
    """From the campaign's own settings, which are locked once it is live."""
    values = {
        "modules": modules,
        "additional_information": information,
        "family_boxes": {"off": list(off), "attend_page": "welcome"} if off else None,
    }
    campaign = SimpleNamespace(active_configuration=SimpleNamespace(values=values))
    assert finish.READS["lists"](None, campaign, WHEN) == unasked


@pytest.mark.parametrize(
    ("backup", "state", "words"),
    [
        ({}, "look", "What changed after that isn't in it."),
        ({"problem": "Late"}, "todo", "Late."),
        ({"kind": "failed", "message": "Drive is full."}, "todo", "Drive is full."),
        (
            {"kind": "none", "message": "No backup has been copied.", "at": None},
            "todo",
            "No backup has been copied.",
        ),
        ({"kind": "disabled", "message": "Turned off."}, "todo", "Turned off."),
        ({"kind": "waiting", "message": "Not yet."}, "todo", "Not yet."),
        (
            {"kind": None, "message": None, "at": None},
            "todo",
            "Off-site copies are not set up.",
        ),
    ],
)
def test_the_backup_says_what_is_wrong_and_is_never_done(backup, state, words):
    """Each outcome in the copy's own words; a good copy stays at Look."""
    backup = FACTS["backup"] | backup
    assert rows(backup=backup)["backup"].state == state
    row = drawn(backup=backup).split('data-finish-row="backup"')[1]
    assert words in row
    assert ("Last copied:" in row) == bool(backup["at"])


@pytest.mark.parametrize(
    ("found", "state", "words"),
    [
        ({"at": None}, "todo", "Not downloaded yet."),
        ({}, "look", "Keep it until next year's site is set up."),
        ({"changed": True}, "todo", "The setup has changed since the last download."),
        (
            {"no_room": [("Guide.pdf", "9.5 MB")]},
            "look",
            "Save these from Hosted files yourself: Guide.pdf (9.5 MB)",
        ),
        (
            {"missing": [("Logo", None)]},
            "todo",
            "Upload it again, then download the file: Logo",
        ),
        (
            {"lost": 2},
            "todo",
            "2 pictures or documents could not be read at the last download",
        ),
        (
            {"unused": 3},
            "look",
            "3 hosted files that no text uses are not in the file.",
        ),
        (
            {"people": 2},
            "look",
            "2 people or addresses that get a report email are not in the file.",
        ),
        (
            {"notices": [("Welcome page", "a year"), ("Our building", "a year")]},
            "look",
            "2 texts to check next year",
        ),
        (
            {"notices": [("Welcome page", "a year (“2054”)")]},
            "look",
            "Welcome page: a year (“2054”) Read every text once next year: the site "
            "can't find everything that belongs to this year.",
        ),
        (
            {"notices": []},
            "look",
            "Read every text once next year: the site can't find everything that "
            "belongs to this year.",
        ),
    ],
)
def test_the_starting_file_says_what_is_not_in_it(found, state, words):
    """To do until the setup as it is now was downloaded; then Look. What is
    left out, and the texts to read, are named beside its button."""
    found = STARTING | found
    assert rows(setup_file=found)["setup_file"].state == state
    row = drawn(setup_file=found).split('data-finish-row="setup_file"')[1]
    text = unescape(" ".join(re.sub(r"<[^>]+>", " ", row).split()))
    assert words in text.replace(" :", ":").replace(" (", " (")


@pytest.mark.parametrize("key", sorted(FACTS))
def test_an_unread_fact_is_never_nothing_left(key):
    """Could not check, with its link kept, and the sentence says so."""
    # The changed pledges are one count of another row's.
    row = rows(**{key: None})[{"changed_pledges": "mismatched"}.get(key, key)]
    assert (row.state, str(row.word)) == ("unknown", "Could not check")
    assert row.parts and all(part.url for part in row.parts)
    assert sentence(**{key: None}) == "1 thing could not be checked."


def test_unread_review_counts_and_an_unread_menu_are_never_done():
    """Counts that failed, or no menu at all, leave no review row at Done."""
    failed = {view.stream: None for view in review_work.STREAMS} | {"leader": None}
    # A menu that lacks one stream's page says nothing about that stream.
    short = chrome()
    del short["entries"][review_work.STREAMS[0].entry]
    for menu, counts in (
        (chrome(), {"counts": failed}),
        ({}, review()),
        (short, review()),
    ):
        found = rows(menu, counts)
        for key in ("accepted", "mismatched"):
            assert found[key].state == "unknown", key
        assert "could not be checked" in sentence(menu, counts)
    empty = rows({})
    assert empty["review"].state == "unknown"


def test_a_count_above_zero_beside_an_unread_one_says_both():
    """What is known to be left is To do; the unread part is still said."""
    counts = review(census={Stage.TO_ENTER_BY_HAND.value: 1}, financial=None)
    assert rows(counts=counts)["accepted"].state == "todo"
    words = sentence(counts=counts)
    assert words.startswith("1 thing is left before")
    assert "could not be checked." in words


def test_a_module_left_out_is_not_in_this_campaign():
    """Without Ministries, the renewals say so and no stream of theirs shows."""
    names = [view.entry for view in review_work.STREAMS]
    ministry = next(
        view.entry for view in review_work.STREAMS if view.stream is Stream.MINISTRY
    )
    menu = chrome(
        dict.fromkeys((ministry, "memberships_to_renew"), navigation.MINISTRY_MISSING)
    )
    found = rows(menu, renewals=None)
    assert ministry in names
    assert (found["renewals"].state, found["renewals"].parts) == ("unset", ())
    label = str(navigation.PAGES[ministry].label)
    for key in ("review", "accepted", "mismatched"):
        assert not any(label in part.label for part in found[key].parts)
    assert "could not be checked" not in sentence(menu, renewals=None)


@pytest.mark.parametrize("error", [DatabaseError("down"), RuntimeError("shape")])
def test_a_failed_read_leaves_the_others_and_is_logged(monkeypatch, caplog, error):
    """One read that fails is None, logged by step; the rest still answer."""
    monkeypatch.setattr(
        finish,
        "READS",
        {
            "held": lambda *_: 3,
            "reports": lambda *_: (_ for _ in ()).throw(error),
        },
    )
    monkeypatch.setattr(finish, "connection", SimpleNamespace(in_atomic_block=False))
    with caplog.at_level(logging.WARNING):
        assert finish.read_facts(None, None, WHEN) == {"held": 3, "reports": None}
    assert len(caplog.records) == 1


def test_every_read_has_its_log_step():
    """The closed list of display steps names each of the page's reads."""
    assert {f"finish_{key}" for key in (*finish.READS, "renewals")} <= set(
        SHAPING_STEPS
    )


def drawn(menu=None, counts=None, **facts):
    """The page's own block, without the Admin shell around it."""
    template = get_template("stewardship/finish-campaign.html").template
    (block,) = [
        node
        for node in template.nodelist.get_nodes_by_type(BlockNode)
        if node.name == "content"
    ]
    context = Context(
        {
            "admin_chrome": menu or chrome(),
            "review": counts or review(),
            "facts": FACTS | facts,
        }
    )
    with context.bind_template(template), context.render_context.push_state(template):
        return block.render(context)


def test_the_page_has_one_download_and_says_each_state_in_words():
    """Nothing to press but the starting file's download, which posts in place;
    a word and an icon per row, and no Family data."""
    main = drawn(archive=MISSING, held=None)
    (form,) = re.findall(r"<form [^>]*>", main)
    assert 'action="/admin/campaign/finish/setup-file/"' in form
    assert "data-export-in-place" in form and "data-export-reread" in form
    assert main.count("<button") == 1
    # The form stays where the row's facts could not be read.
    assert "<form" in drawn(setup_file=None)
    assert re.findall(r'data-finish-row="(\w+)"', main) == sum(KEYS, [])
    for word in ("To do", "Done", "Could not check"):
        assert word in main
    assert "Not downloaded yet." in main


def test_the_page_words_what_a_row_depends_on():
    """The last refresh, and what to do about report emails, only while one is
    scheduled."""
    html = drawn(reports=1)
    assert "Checked against ParishSoft as of" in html
    assert "Pause them, or let them go on" in html
    assert "Pause them, or let them go on" not in drawn()


def test_a_greyed_page_says_why():
    """A page that the menu greys out has no link, and its reason (UI-R-013)."""
    html = drawn(chrome({"past_campaigns": "Not now"}))
    assert "<span>Past campaigns (Not now)</span>" in html


def test_the_page_keeps_every_row_and_link_whatever_the_counts():
    """UI-R-011: a page read again has the same rows and links, so none moves."""

    def shape(html):
        """The rows, and how many lines, links and counts they draw."""
        return (
            re.findall(r'data-finish-row="(\w+)"', html),
            html.count('class="finish-line'),
            html.count("<a href="),
            html.count('class="finish-count'),
        )

    busy = drawn(
        chrome(census={Stage.UPDATING.value: 1}),
        review(census={Stage.TO_ENTER_BY_HAND.value: 9}, financial={NOT_SEEN: 2}),
        held=HELD,
        uncertain={"count": 3, "mode": "production"},
        reports=2,
        archive=MISSING,
        renewals=RENEW | {"ended": 5},
    )
    assert shape(busy) == shape(drawn())
