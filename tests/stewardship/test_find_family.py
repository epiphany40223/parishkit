"""The header's Find a Family box (#561, NAV-19) without a database.

Who is offered the box, the markup its script and screen readers rely on,
and the results fragment. The search itself, its role checks and audit run
against PostgreSQL in ``database/test_directories_postgresql.py``; the
keyboard and load behavior in ``browser/test_find_family.py``.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from django.template import engines
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import reverse

from parishkit.stewardship.accounts import admin_context, admin_navigation
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.reports.directories import FIND_LIMIT

from .directory_samples import STAFF

CAMPAIGN = SimpleNamespace(
    pk=UUID(int=561),
    state="active",
    ever_active=True,
    structural_locked=True,
    active_configuration=SimpleNamespace(
        values={"modules": ["financial"]}, ends_at=datetime(2154, 11, 10, tzinfo=UTC)
    ),
)
FAMILY = UUID(int=7)
PAGE = "{% extends 'stewardship/admin-page.html' %}{% block content %}{% endblock %}"


def _chrome(roles, campaign=CAMPAIGN, ministries=frozenset()):
    """The header's box for a viewer with ``roles``, as the chrome builds it."""
    actor = Principal(UUID(int=1), frozenset(roles), ministries)
    admin = "administrator" in roles
    items = admin_context._navigation_items(
        actor, admin, campaign, SimpleNamespace(mode="production"), True
    )
    return admin_context._find_family(actor, items, campaign)


def test_only_administrators_and_staff_with_a_campaign_get_the_box():
    """Ministry leaders get none, and nobody does without a current campaign."""
    expected = {"url": reverse("admin:find_family")}
    assert _chrome({"administrator", "staff", "ministry_leader"}) == expected
    assert _chrome({"staff"}) == expected
    assert _chrome({"ministry_leader"}, ministries=frozenset({5})) is None
    assert _chrome({"staff"}, campaign=None) is None


def test_the_search_route_is_a_non_page_action():
    """It is no menu page and has no breadcrumbs of its own."""
    assert "find_family" in admin_navigation.NON_PAGES
    assert "find_family" not in admin_navigation.PAGES


def _page(find_family):
    """An Admin page's sidebar with (or without) the box."""
    now = datetime(2026, 10, 6, tzinfo=UTC)
    chrome = {
        "sections": [],
        "breadcrumbs": [],
        "find_family": find_family,
        "server_now": now,
        "idle_deadline": now,
        "absolute_deadline": now,
    }
    return (
        engines["django"]
        .from_string(PAGE)
        .render({"admin_chrome": chrome}, request=RequestFactory().get("/admin/"))
    )


def test_the_sidebar_box_is_a_labelled_post_search():
    """A CSRF POST form with a visibly labelled field, a live status and its
    results, at the top of the sidebar (#2662)."""
    url = reverse("admin:find_family")
    html = _page({"url": url})
    box = html[html.index("data-find-family>") : html.index("data-find-family-results")]
    assert f'<form method="post" action="{url}"' in box
    assert 'role="search"' in box and 'name="csrfmiddlewaretoken"' in box
    assert '<label class="label" for="find-family-search">Find a Family</label>' in box
    assert 'id="find-family-search" name="search"' in box
    assert 'aria-controls="find-family-results"' in box and "aria-expanded" not in box
    assert 'role="status" aria-live="polite"' in box
    help_text = box[box.index('id="find-family-help"') :]
    help_text = help_text[: help_text.index("</span>")]
    for words in ("Family name", "Member's name", "DUID", "envelope number", "address"):
        assert words in help_text, words
    assert '<script src="/static/stewardship/find-family-v1.js" defer>' in html
    assert "data-find-family" not in _page(None)


def _results(rows, total, search="ex"):
    """The results fragment for ``rows`` out of ``total`` matches."""
    return render_to_string(
        "stewardship/find-family-results.html",
        {
            "rows": rows,
            "total": total,
            "more": total > len(rows),
            "search": search,
            "campaign_id": CAMPAIGN.pk,
            "directory_url": "/admin/directory/",
            # A viewer who may open the Timeline (#1570's shared link).
            "request": STAFF,
        },
    )


def test_results_open_the_timeline_and_offer_the_rest_in_the_directory():
    """Each match links its timeline; more matches post the search there."""
    rows = [
        {
            "family_id": str(FAMILY),
            "display_name": "Example, Anna and Ben",
            "street": "9 <Elm> St",
            "family_duid": 12,
            "envelope": "345",
        },
        {
            "family_id": None,
            "display_name": "Newcomer",
            "street": "",
            "family_duid": 13,
            "envelope": None,
        },
    ]
    html = _results(rows, 1234, search='"><b>x')
    assert "1,234 Families found" in html
    timeline = reverse("admin:timeline", args=[FAMILY])
    # The street first (#4045).
    details = "9 &lt;Elm&gt; St · DUID 12 · Envelope 345"
    assert f'<a href="{timeline}" data-find-family-result>' in html
    assert f">{details}</span></a>" in html
    # A Family without a campaign record has no timeline to open.
    assert "Newcomer</span> <span" in html and html.count("<a ") == 1
    assert "DUID 13 · No campaign record yet" in html
    # The rest: a POST to the directory carrying the escaped search text.
    assert '<form method="post" action="/admin/directory/"' in html
    assert 'name="search" value="&quot;&gt;&lt;b&gt;x"' in html
    assert "See all 1,234 in the Campaign Family directory" in html


def test_results_say_when_one_or_none_match():
    """Singular wording, and a hint when nothing matches; no See all."""
    one = {"family_id": str(FAMILY), "display_name": "A", "family_duid": 1}
    html = _results([one], 1)
    assert "1 Family found" in html and "See all" not in html
    html = _results([], 0)
    # Only the first sentence is the summary that is read aloud.
    said = "<span data-find-family-summary>No Family matches.</span> Check the spell"
    assert said in html and html.count("data-find-family-summary") == 1
    assert "may not be in this campaign." in html and "<ul" not in html


def test_the_script_waits_for_a_pause_and_posts():
    """No request per keystroke, and the text never goes in a URL."""
    script = (
        Path(admin_context.__file__).parent
        / "static"
        / "stewardship"
        / "find-family-v1.js"
    ).read_text(encoding="utf-8")
    assert "const PAUSE = 300;" in script and "const MINIMUM = 2;" in script
    assert 'method: "POST"' in script and "AbortController" in script
    assert "fetch(form.action, {" in script and "?search" not in script


def _row(duid, envelope, name="Family", family_id=None):
    """One directory selection row with only what the box reads."""
    return {
        "family_id": family_id,
        "family_name": name,
        "heads": [],
        "family_duid": duid,
        "envelope": envelope,
        "address": {"primaryAddress1": " ", "primaryAddress2": f"{duid} Oak St "},
    }


def _find(monkeypatch, text, page, total, exact=()):
    """Run ``find_families`` against a fake database; return it and its statements.

    The selection returns ``page`` (with ``total`` matches in all) unless the
    call is restricted to one Family, when it returns that Family from
    ``exact``. The exact-number lookup returns the ids of ``exact``.
    """
    import json

    from parishkit.stewardship.reports import directories

    statements = []

    class Cursor:
        """Answers the selection and the exact-number lookup."""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, parameters):
            statements.append((sql, parameters))

        def _report(self, rows):
            """A selection answer holding ``rows``."""
            report = {"rows": rows, "total": total, "metadata": {"source_id": "s"}}
            return (json.dumps(report),)

        def fetchone(self):
            options = json.loads(statements[-1][1][1])
            # The likely Family first (#4045), before the list is cut.
            assert options["filters"] == {"sort": "likely"}
            if options.get("exact"):
                chosen = options["family_id"]
                return self._report([r for r in exact if r["family_id"] == chosen])
            return self._report(page)

        def fetchall(self):
            assert statements[-1][0] is directories.EXACT_FAMILIES
            assert statements[-1][1]["number"] == text
            return [(row["family_id"],) for row in exact]

    monkeypatch.setattr(
        directories, "connection", SimpleNamespace(cursor=lambda: Cursor())
    )
    monkeypatch.setattr(
        directories,
        "selection_parameters",
        lambda *args, **kwargs: {"exact": False, "family_id": None, "filters": {}},
    )
    found = directories.find_families(
        UUID(int=561), directories.DirectoryQuery(search=text)
    )
    # Every selection call reads page 1: an unpaged read (None) builds every
    # matched row, which took close to a minute for a broad digit search.
    pages = [
        parameters[2] for sql, parameters in statements if isinstance(parameters, tuple)
    ]
    assert pages == [1] * len(pages), pages
    return found, statements


def test_an_exact_match_on_the_page_is_listed_first(monkeypatch):
    """Exact envelope or DUID Families lead; the rest keep their order (#712)."""
    page = [_row(1120, "5"), _row(512, None), _row(9, "12"), _row(12, "77")]
    found, statements = _find(monkeypatch, "12", page, total=4)
    assert [row["family_duid"] for row in found["rows"]] == [9, 12, 1120, 512]
    # The first street line that is not blank.
    assert found["rows"][0]["street"] == "9 Oak St"
    # The page holds every match, so nothing more is read.
    assert len(statements) == 1 and statements[0][1][2] == 1
    # Text that is not a whole number, or no exact match, never reorders.
    for text in ("Smith", "45"):
        found, statements = _find(monkeypatch, text, page, total=40)
        assert [row["family_duid"] for row in found["rows"]] == [1120, 512, 9, 12]
    assert len(_find(monkeypatch, "Smith", page, total=400)[1]) == 1


def test_a_broad_number_search_reads_a_bounded_number_of_statements(monkeypatch):
    """Page 1, one lookup and one one-Family read, however many match (#712).

    The exact Family is past the selection's first page of 50, so it is
    looked up and listed first; the total is still the selection's.
    """
    from parishkit.stewardship.reports import directories

    page = [_row(1000 + index, str(index + 100)) for index in range(50)]
    exact = [_row(4022, "7", family_id=str(UUID(int=4022)))]
    found, statements = _find(monkeypatch, "4022", page, total=2700, exact=exact)
    assert found["total"] == 2700 and len(found["rows"]) == FIND_LIMIT
    assert found["rows"][0]["family_duid"] == 4022
    assert [row["family_duid"] for row in found["rows"][1:]] == list(
        range(1000, 1000 + FIND_LIMIT - 1)
    )
    assert len(statements) == 3
    assert [parameters[2] for _sql, parameters in statements[::2]] == [1, 1]
    assert statements[1][0] is directories.EXACT_FAMILIES
    # An exact Family already on the page is not read again.
    page[3] = exact[0]
    found, statements = _find(monkeypatch, "4022", page, total=2700, exact=exact)
    assert found["rows"][0]["family_duid"] == 4022
    assert [row["family_duid"] for row in found["rows"]].count(4022) == 1
    assert len(statements) == 2


def _picks(rows, total):
    """The Add answer (#531) for ``rows`` out of ``total`` matches."""
    return render_to_string(
        "stewardship/find-family-pick-results.html",
        {"rows": rows, "total": total, "more": total > len(rows), "search": "ex"},
    )


def test_pick_results_add_a_duid_and_open_nothing():
    """A Family that can be tried has Add, with its DUID and name; nothing
    is a link.

    A Family that can't be tried (its ``reason``, from pick_reasons) has no
    Add and says "Can't be tried: …" in its place (#3227 D8). No "See all"
    leaves the page; more matches ask for more of the name instead. The
    labels say "Family DUID", never a bare "DUID" or "Family ID" (#3233).
    """
    rows = [
        {
            "family_id": str(FAMILY),
            "display_name": "Example, <b>Anna</b>",
            "street": "9 Elm St",
            "family_duid": 12,
            "envelope": "345",
            "reason": None,
        },
        {
            "family_id": None,
            "display_name": "Newcomer",
            "family_duid": 13,
            "envelope": None,
            "reason": "not part of this campaign",
        },
    ]
    html = _picks(rows, 9)
    assert "<a " not in html and "<form" not in html and "See all" not in html
    assert "9 Families found. The first 2 are listed; type more of the name" in html
    assert html.count("data-family-pick=") == 1
    assert 'data-find-family-result data-family-pick="12"' in html
    assert 'data-family-name="Example, &lt;b&gt;Anna&lt;/b&gt;"' in html
    assert '>Add<span class="visually-hidden"> Example, &lt;b&gt;Anna' in html
    assert ">9 Elm St · Family DUID 12 · Envelope 345</span>" in html
    assert "Family DUID 13 · Can't be tried: not part of this campaign" in html
    assert "Family ID" not in html
    one = _picks(rows[:1], 1)
    assert "1 Family found" in one and "type more" not in one
    none = _picks([], 0)
    assert "No Family matches." in none and "<ul" not in none


def test_pick_reasons_say_why_a_family_cannot_be_tried(monkeypatch):
    """The Add answer's reasons are prepare's own (``_choice``), in a
    campaign leader's words, and None for a Family that is ready."""
    from parishkit.stewardship.accounts import campaign_family_test as intake

    class Rows(list):
        """A queryset stand-in: filter() and first() over fixed rows."""

        def filter(self, **lookup):
            return self

        def first(self):
            return self[0] if self else None

    source = SimpleNamespace(snapshot_id=1, generation=2)
    population = SimpleNamespace(
        population_dirty=False, source_snapshot_id=1, source_generation=2
    )
    families = Rows(
        SimpleNamespace(
            pk=duid,
            family_duid=duid,
            source_generation=2,
            active=True,
            portal_eligible=True,
            email_eligible=True,
            email_deliverable=deliverable,
        )
        for duid, deliverable in ((1, True), (2, False))
    )
    monkeypatch.setattr(intake.CampaignCredentialState, "objects", Rows([population]))
    monkeypatch.setattr(intake.SourceCurrent, "objects", Rows([source]))
    monkeypatch.setattr(intake.FamilyCampaign, "objects", families)
    reasons = intake.pick_reasons(UUID(int=1), [1, 2, 3])
    assert reasons[1] is None
    assert str(reasons[2]).startswith("ParishSoft has no email address")
    assert str(reasons[3]) == "not part of this campaign"


def test_the_script_sets_up_every_box_and_adds_without_repeats():
    """Each box on a page is its own; Add never repeats a DUID or overfills,
    and Add and Remove check the hidden list in place (#3227 D7)."""
    script = (
        Path(admin_context.__file__).parent
        / "static"
        / "stewardship"
        / "find-family-v1.js"
    ).read_text(encoding="utf-8")
    assert 'document.querySelectorAll("[data-find-family]").forEach(setup);' in script
    assert 'document.querySelector("[data-find-family]")' not in script
    assert "box.dataset.findFamilyPick" in script
    # Add and Remove post the list's form, which ui-v1.js answers in place.
    assert "field.form?.requestSubmit();" in script
    assert '"[data-family-remove]"' in script
    # Add reads the list with its own rules, as the server's
    # parse_family_duids does: its white space, whole tokens, length and range.
    for rule in ("rules.space", "rules.token", "rules.longest", "rules.limit"):
        assert rule in script, rule
    assert "number >= 1n && number < 2n ** 63n" in script
    # Short words naming the Family, so they fit the reserved line; repeats
    # are announced.
    for words in ("is already chosen.", "Families are chosen, the most", "Added "):
        assert words in script, words
    assert "clearTimeout(told);" in script


def _chosen_families(find_family, families=()):
    """Try this email as real Families with (or without) the header's box."""
    from parishkit.stewardship.accounts.campaign_family_test_views import (
        FamilyTestForm,
    )

    now = datetime(2026, 12, 1, tzinfo=UTC)
    chrome = {
        "sections": [],
        "breadcrumbs": [],
        "find_family": find_family,
        "server_now": now,
        "idle_deadline": now,
        "absolute_deadline": now,
    }
    return render_to_string(
        "stewardship/campaign-mail-families.html",
        {
            "admin_chrome": chrome,
            "campaign": SimpleNamespace(
                active_configuration=SimpleNamespace(name="Annual campaign")
            ),
            "subject": "Welcome",
            "testing_recipient": "testing@example.org",
            "epoch_ready": True,
            "links_ready": True,
            "limit": 10,
            "available": 10,
            "form": FamilyTestForm(),
            "families": families,
            "items": [],
            "refresh_url": "/admin/campaign/content/test/x/families/",
        },
        request=RequestFactory().get("/admin/"),
    )


def test_a_chosen_row_is_removed_by_the_trash_can():
    """A row's Remove draws the trash can other tables' Delete draws, not a
    circle, and is still named Remove (UI-R-032). A row that can't be tried
    gives the page script its reason for the status line; a Ready one does
    not."""
    from parishkit.stewardship.accounts.campaign_family_test_views import _row

    families = [
        _row(SimpleNamespace(name=name, duid=duid, eligible=ready, reason=reason))
        for name, duid, ready, reason in (
            ("Sample, Carol", 7, True, "eligible"),
            ("Example, Ivy", 8, False, "stale_source"),
        )
    ]
    html = _chosen_families(None, families)
    body = html[html.index("<tbody>") : html.index("</tbody>")]
    ready, blocked = re.findall(r"<tr.*?</tr>", body, re.S)
    trash = render_to_string(
        "stewardship/components/action-icon.html", {"icon": "delete"}
    ).strip()
    for row, name in ((ready, "Sample, Carol"), (blocked, "Example, Ivy")):
        button = re.search(r"<button.*?</button>", row, re.S)[0]
        assert trash in button and "<circle" not in button
        assert f'aria-label="Remove {name}"' in button
        assert f'title="Remove {name}"' in button
    assert "data-family-reason" not in ready
    assert 'data-family-reason="waiting for the next ParishSoft update"' in blocked


def test_chosen_families_offers_its_own_box_outside_the_checked_region():
    """Add a Family posts pick=1 and names the hidden list (#531, #3227).

    It is drawn only when the header's box is offered (the same route and
    checks), outside the regions a check replaces, so a check never clears
    it; its Add status line is reserved, so nothing moves when it fills.
    """
    url = reverse("admin:find_family")
    html = _chosen_families({"url": url})
    start = html.index('data-find-family data-find-family-pick="id_families"')
    region = html.index('<div id="family-test-chosen" data-in-place-region>')
    assert start < region
    box = html[start:region]
    assert f'<form method="post" action="{url}" autocomplete="off" role="search"' in box
    assert 'aria-label="Add a Family"' in box
    assert '<input type="hidden" name="pick" value="1">' in box
    assert '<label for="family-test-search">Add a Family</label>' in box
    assert "Type a name, envelope number, street, phone number or Family DUID" in box
    assert 'aria-controls="family-test-search-results"' in box
    field = box[box.index('<div class="find-family-field">') :]
    assert field.index('id="family-test-search"') < field.index(
        'class="help find-family-added" id="family-test-added" role="status" '
        "data-find-family-added"
    )
    assert field.index("data-find-family-added") < field.index(
        'id="family-test-search-results"'
    )
    # The list is hidden, never a box to type DUIDs in (#3227 D6).
    assert re.search(r'<input type="text" name="families"[^>]* hidden', html)
    assert "Family DUIDs, one per line" not in html
    without = _chosen_families(None)
    assert "data-find-family-pick" not in without
    assert "Add a Family uses the Campaign Family directory" in without
