"""What the review of changed Ministry leader roles says (#3801), no database.

The numbers are SQL's (``database/test_ministries_without_leader_postgresql``
holds them to the leaders definition); these are the words for them and how the
review draws them.
"""

from datetime import UTC, datetime
from html import unescape
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import campaign_preview, campaign_views
from parishkit.stewardship.accounts.ministries_without_leader import LeaderRoleEffect

AS_OF = datetime(2054, 9, 1, 12, tzinfo=UTC)
NOBODY = "Nobody gains or loses a Ministry by this change."
NO_DATA = (
    "No ParishSoft data has been loaded yet, so this review can't say who gains or "
    "loses Ministries."
)


NOT_COUNTED = (
    "Who gains or loses Ministries couldn't be counted. You can still apply this "
    "change."
)


def effect(**numbers):
    """An effect with zero for what is not given."""
    names = ("losing", "losing_all", "gaining", "unled_before", "unled_after")
    return LeaderRoleEffect(as_of=AS_OF, **(dict.fromkeys(names, 0) | numbers))


def reviewed(monkeypatch, found):
    """The review's leaders for ``found``, whatever the campaign's values."""
    monkeypatch.setattr(campaign_preview, "leader_role_effect", lambda *_: found)
    return campaign_preview.leader_effect({}, {})


@pytest.mark.parametrize(
    ("numbers", "words"),
    [
        ({}, NOBODY),
        # Ministries nobody leads, now or later, are not this change's doing.
        ({"unled_before": 2, "unled_after": 2}, NOBODY),
        (
            {"unled_before": 2, "unled_after": 3},
            f"{NOBODY} 3 of this campaign's Ministries will have no leader (now 2).",
        ),
        ({"gaining": 1}, "1 person will gain at least one Ministry."),
        (
            {"gaining": 1200, "unled_before": 3, "unled_after": 1},
            "1,200 people will gain at least one Ministry. "
            "1 of this campaign's Ministries will have no leader (now 3).",
        ),
        ({"losing": 1}, "1 person will lose at least one Ministry."),
        (
            {"losing": 1, "losing_all": 1, "unled_after": 1},
            "1 person will no longer lead any Ministry. "
            "1 of this campaign's Ministries will have no leader (now 0).",
        ),
        (
            {"losing": 3, "losing_all": 3},
            "3 people will no longer lead any Ministry.",
        ),
        (
            {"losing": 1300, "losing_all": 1, "gaining": 2},
            "1,300 people will lose at least one Ministry. "
            "1 of them will no longer lead any. "
            "2 people will gain at least one Ministry.",
        ),
    ],
)
def test_the_words_for_each_effect(monkeypatch, numbers, words):
    """Losses first, then gains, then Ministries, with the time of the data."""
    assert reviewed(monkeypatch, effect(**numbers)) == {"words": words, "as_of": AS_OF}


def test_no_data_yet_is_said(monkeypatch):
    """Before any ParishSoft data the review still opens, and says so."""
    assert reviewed(monkeypatch, None) == {"words": NO_DATA, "as_of": None}


def test_a_failed_count_is_said_and_logged_without_its_text(monkeypatch, caplog):
    """The numbers only inform: the review goes on, and the log has the kind of
    failure but nothing the database said (#3801)."""

    def broken(*_values):
        """The database refuses, naming somebody."""
        raise DatabaseError("Leader Example")

    monkeypatch.setattr(campaign_preview, "leader_role_effect", broken)
    found = campaign_preview.leader_effect({}, {})
    assert found == {"words": NOT_COUNTED, "as_of": None}
    assert "report_shaping_failed" in caplog.text
    assert "Leader Example" not in caplog.text


def test_only_changed_leader_roles_are_counted(monkeypatch):
    """No question for another setting; the rest of a review counts with them."""
    asked = []
    monkeypatch.setattr(
        campaign_views, "leader_effect", lambda *values: asked.append(values)
    )
    saved = {"modules": ["ministry"], "ministry_duids": [4], "name": "A"}
    campaign = SimpleNamespace(active_configuration=SimpleNamespace(values=saved))
    assert campaign_views._leaders(campaign, {"name": ("A", "B")}) is None
    assert asked == []
    changed = {
        "ministry_leader_roles": (["Chairperson", "Staff"], ["Staff"]),
        "ministry_duids": ([4], [4, 9]),
    }
    campaign_views._leaders(campaign, changed)
    roles = {"ministry_leader_roles": ["Staff"]}
    assert asked == [(saved, saved | roles | {"ministry_duids": [4, 9]})]


def drawn(leaders, compact=True):
    """The review fragment for ``leaders``."""
    return render_to_string(
        "stewardship/campaign-settings-review.html",
        {
            "review": {
                "changes": [{"label": "Roles", "before": "A", "after": "B"}],
                "leaders": leaders,
                "notes": [],
                "compact": compact,
                "preview": "signed",
            }
        },
    )


@pytest.mark.parametrize(
    ("found", "words"),
    [
        (effect(losing=1, losing_all=1, unled_after=1), "1 person will no longer"),
        (effect(losing=30), "30 people will lose at least one Ministry."),
        (effect(), NOBODY),
        (None, "No ParishSoft data has been"),
    ],
    ids=["last leader", "many", "nobody", "no data"],
)
def test_it_is_a_plain_notice_in_every_case(monkeypatch, found, words):
    """A change that can be undone is no caution (UI-R-024): no warning look,
    icon or word. The time is there only with numbers, and the dialog's
    description takes the notice in."""
    text = drawn(reviewed(monkeypatch, found))
    assert '<p class="notice" role="note" id="campaign-review-leaders">' + words in (
        unescape(text)
    )
    assert "notice-warning" not in text and "Warning:" not in text
    assert "<svg" not in text
    assert text.count("data-local-instant") == (found is not None)
    assert ("ParishSoft data as of <time datetime=" in text) is (found is not None)
    assert (
        'data-review-describedby="campaign-review-summary campaign-review-leaders"'
        in text
    )


def test_only_a_review_of_leader_roles_has_the_notice(monkeypatch):
    """Not one of other settings; a full review has it as a compact one does."""
    assert "campaign-review-leaders" not in drawn(None)
    assert "campaign-review-leaders" in drawn(
        reviewed(monkeypatch, effect()), compact=False
    )
