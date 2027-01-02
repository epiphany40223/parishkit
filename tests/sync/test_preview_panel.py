"""The Preview panel of a module's pages (Sync UI spec, "Configuration form";
#2214 task 9), against the planned modules."""

from datetime import timedelta

import pytest

from parishkit.sync.jobs import panel, previews, queue
from parishkit.sync.jobs.models import PreviewResult
from parishkit.sync.modules import storage

from .planned_jobs import GROUPS

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
RULE = {"group": "lectors@example.org", "enabled": True, "notify": "", "sources": []}
PAT = "pat@example.org"


@pytest.fixture
def rule(monkeypatch):
    """A stored rule's id, with every credential there."""
    monkeypatch.setattr(previews, "missing_credential", lambda module: "")
    return storage.add_record(GROUPS.module, "rules", RULE, actor=PAT)[1]


@pytest.fixture
def url(rule):
    """The rule's page."""
    return f"/modules/{GROUPS.module}/rules/{rule}/"


def ask(rule):
    """Ask for a Preview of an edit of that rule."""
    from django.utils import timezone

    base = storage.record_base(GROUPS.module, rule)
    data = {**RULE, "notify": "office@example.org"}
    edit = storage.edit_record(GROUPS.module, "rules", rule, data, base=base)
    return previews.ask(storage.draft(edit), PAT, timezone.now())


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
    assert 'id="cf-preview-h"' not in html
    assert 'id="cf-preview" aria-describedby' in html


def test_the_page_shows_it_in_line_and_then_what_it_would_do(signed_in, rule, url):
    """What a module says is escaped."""
    run = ask(rule)
    html = signed_in.get(url).content.decode()
    assert "Next in line" in html and "is still under way" in html
    result = finish(run, added=1, unchanged=3)
    result.changes = [["Add", "<script>alert(1)</script>", "So it is"]]
    result.save()
    html = signed_in.get(url).content.decode()
    assert (
        "Adds\xa01, 3\xa0unchanged" in html
        and "It tried edits that are not saved" in html
    )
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
