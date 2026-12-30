"""Which stored texts are versions of one page or email (#4402), without SQL."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import content_history
from parishkit.stewardship.accounts.content_forms import sample_render
from parishkit.stewardship.accounts.content_versions import Version, texts_of

START = datetime(2054, 9, 1, 12, tzinfo=UTC)


def version(name, day, *, kind="page", slot="welcome", subject=None, words=None):
    """The record ``name``, first applied ``day`` days on, its words its name's."""
    return Version(
        name,
        uuid4(),
        kind,
        slot,
        subject,
        START + timedelta(days=day),
        words=(words or name, words or name),
    )


def ids(texts):
    """Each text's version IDs, oldest first."""
    return {key: [row.id for row in rows] for key, rows in texts.items()}


def test_a_page_is_one_text_by_its_place_also_after_a_removal():
    """The gap between two texts of a page makes no second page."""
    texts = texts_of(
        [version("a", 0), version("x", 0, slot="review"), version("b", 5)], {}
    )
    assert ids(texts) == {("page", "welcome"): ["a", "b"], ("page", "review"): ["x"]}
    first, second = texts["page", "welcome"]
    assert first.replaced_at == second.applied_at and second.replaced_at is None


def test_unchanged_words_make_no_version():
    """Removed and written again alike: one version, with the ID in force and
    the time it was first applied. A return to older words is a new version."""
    texts = texts_of(
        [
            version("a", 0, words="one"),
            version("b", 1, words="one"),
            version("c", 2, words="two"),
            version("d", 3, words="one"),
        ],
        {},
    )
    rows = texts["page", "welcome"]
    assert [row.id for row in rows] == ["b", "c", "d"]
    assert rows[0].applied_at == START
    assert rows[0].replaced_at == rows[1].applied_at


def test_a_changed_subject_alone_is_a_version():
    """The subject is part of an email's text."""
    texts = texts_of(
        [
            version(
                "a", 0, kind="email", slot="confirmation", subject="One", words="w"
            ),
            version(
                "b", 1, kind="email", slot="confirmation", subject="Two", words="w"
            ),
        ],
        {},
    )
    assert ids(texts) == {("email", "confirmation"): ["a", "b"]}


def test_reminders_follow_their_place_and_never_their_subject():
    """Two reminders with one subject stay two texts; an edit that changes the
    subject stays one; a reminder with no known place stands alone."""
    rows = [
        version(name, day, kind="email", slot="reminder", subject=subject)
        for name, day, subject in (
            ("a", 0, "Same"),
            ("b", 0, "Same"),
            ("c", 1, "Other"),
            ("d", 2, "Same"),
        )
    ]
    places = {"a": (0, "a"), "b": (0, "b"), "c": (0, "a")}
    assert ids(texts_of(rows, places)) == {
        ("email", (0, "a")): ["a", "c"],
        ("email", (0, "b")): ["b"],
        ("email", "d"): ["d"],
    }


@pytest.mark.parametrize(
    ("kind", "slot", "tab"),
    [
        ("page", "welcome", "form"),
        ("page", "own_2", "form"),
        ("page", "login_help", "outside"),
        ("email", "reminder", "emails"),
        ("page", "submission_confirmation", None),
        ("email", "daily_digest", None),
    ],
)
def test_the_way_to_change_a_text_is_its_tab(kind, slot, tab):
    """A retired text has no editor, so its page gives no link to one."""
    url = content_history._change_url({"kind": kind, "slot": slot})
    assert url == (f"/admin/campaign/content/?tab={tab}" if tab else "")


def test_an_earlier_version_keeps_its_own_words(monkeypatch):
    """Where a page's old default is drawn as today's, its version in the
    history still shows what it said."""
    from parishkit.stewardship.accounts import content_forms

    monkeypatch.setattr(
        content_forms, "drawn_values", lambda values: values | {"html": "<p>New</p>"}
    )
    values = {
        "kind": "page",
        "slot": "ministry",
        "subject": None,
        "html": "<p>Old</p>",
        "text": "Old",
    }
    options = {
        "parish": {"name": "Sample parish"},
        "campaign": {
            "name": "Annual campaign",
            "year_label": "2055",
            "start_date": "2054-10-01",
            "end_date": "2054-10-31",
            "timezone": "America/New_York",
            "financial": None,
        },
        "mark": True,
    }
    assert "New" in sample_render(values, **options)["html"]
    assert "Old" in sample_render(values, **options, as_written=True)["html"]
