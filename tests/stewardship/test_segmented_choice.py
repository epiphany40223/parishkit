"""The shared binary choice (#1535; ui-conventions spec, "Binary choices").

A single choice between two views of an Admin page is a segmented pair
(components/segmented-choice.html): a labelled group of two in-place links,
the chosen one aria-current (or, on a private-POST page, two small POST
forms). These tests render the component, check the Participation page's
Families counted links, and guard against a new two-option menu in an
Admin template, including the loop-built menu the directory drew before
#1535. Roster changes to enter's Show pair became its worklist's Stage
filter (#1687), a row filter with more than two choices. A stored two-way
setting of a form (components/choice-pair.html, #1962 review) is the same
look as two radios; the pages that draw one are checked by name.
"""

import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.reports.workspace import ReportQuery
from parishkit.stewardship.reports.workspace_views import scope_links

TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)
COMPONENT = "stewardship/components/segmented-choice.html"
# Pages whose two-option menu was built from a loop, which the written-option
# guard cannot count (#1535): no menu for that choice, and the view no
# longer hands the template the choice's options (the context name the loop
# read). The directory's choice then became the site's mode (#2324), so the
# page draws no pair and sends no mode at all.
CONVERTED = {
    "directory.html": ("mode", "modes", "reports/directory_views.py"),
}
SOURCE = Path(__file__).parents[2] / "src/parishkit/stewardship"
# Two-option menus an Admin template may still draw, each with its reason.
# Keep empty unless a reason is recorded here.
TWO_OPTION_SELECTS = {}
# A page on the ungated base.html is not an Admin page; Admin pages extend
# admin-page.html. The rule covers Admin pages only.
FAMILY_PAGE = re.compile(r"\{%\s*extends\s+['\"]stewardship/base\.html['\"]")
# A <select> and its body, and an <option> tag inside it.
SELECT = re.compile(r"<select\b([^>]*)>(.*?)</select>", re.S)
OPTION = re.compile(r"<option\b")


def render(chosen):
    """The component for a Production | Testing rehearsal pair."""
    return render_to_string(
        COMPONENT,
        {
            "choice_id": "mode",
            "region_id": "table",
            "label": "Records shown",
            "first_key": "mode-production",
            "first_label": "Production",
            "first_href": "/timeline?mode=production",
            "second_key": "mode-testing",
            "second_label": "Testing rehearsal",
            "second_href": "/timeline?mode=testing",
            "chosen": chosen,
        },
    )


def test_the_pair_is_a_labelled_group_of_two_in_place_links():
    """A group named by its visible label; each segment an in-place link to
    its view, ending in the region's fragment; only the chosen one is
    aria-current."""
    html = render("mode-testing")
    group = re.search(r"<div [^>]*>", html).group(0)
    assert 'role="group"' in group and 'aria-labelledby="mode-label"' in group
    assert 'id="mode-label">Records shown</span>' in html
    links = re.findall(r"<a [^>]*>[^<]*</a>", html)
    assert links == [
        '<a href="/timeline?mode=production#table" data-in-place="mode-production">'
        "Production</a>",
        '<a href="/timeline?mode=testing#table" data-in-place="mode-testing"'
        ' aria-current="page">Testing rehearsal</a>',
    ]
    assert html.count('aria-current="page"') == 1
    assert render("mode-production").count('aria-current="page"') == 1


def test_a_post_pair_is_two_small_read_forms():
    """On a private-POST page each segment is a POST form to the page, a
    read beside the filter form, carrying the applied filters except the
    choice itself, which its button sends; the chosen button is
    aria-current, and the label's help is a toggletip."""
    html = render_to_string(
        COMPONENT,
        {
            "choice_id": "mode",
            "region_id": "table",
            "label": "Responses shown",
            "tip": "Which responses are shown.",
            "action": "/families/",
            "name": "mode",
            "fields": {"search": "Ex <a>", "mode": "testing", "mailing": "no"},
            "first_key": "mode-production",
            "first_value": "production",
            "first_label": "Production",
            "second_key": "mode-testing",
            "second_value": "testing",
            "second_label": "Testing rehearsal",
            "chosen": "mode-testing",
            "filters": True,
        },
    )
    assert "<a " not in html
    assert 'id="mode-tip"' in html and 'aria-describedby="mode-label"' in html
    forms = re.findall(r"<form [^>]*>.*?</form>", html, re.S)
    assert len(forms) == 2
    for form, key in zip(forms, ("mode-production", "mode-testing"), strict=True):
        tag = re.match(r"<form [^>]*>", form).group(0)
        assert tag == (
            '<form method="post" action="/families/#table" autocomplete="off"'
            f' data-in-place="{key}" data-in-place-read data-in-place-filters>'
        )
        hidden = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', form)
        assert hidden == [("search", "Ex &lt;a&gt;"), ("mailing", "no")]
    assert re.findall(r"<button type=\"submit\"[^>]*>[^<]*</button>", html) == [
        '<button type="submit" name="mode" value="production">Production</button>',
        '<button type="submit" name="mode" value="testing" aria-current="page">'
        "Testing rehearsal</button>",
    ]


def test_scope_links_keep_the_view_and_return_to_the_first_page():
    """Each Families counted segment keeps the daily table's sort and size
    and an explicit zone, and goes back to the first page."""
    query = ReportQuery(
        scope="historical",
        timezone="America/Chicago",
        page=3,
        sort="date_asc",
        size="100",
    )
    links = scope_links(query)
    assert set(links) == {"historical", "current"}
    for scope, link in links.items():
        address = urlsplit(link)
        assert address.path == reverse("admin:response_dashboard")
        assert dict(parse_qsl(address.query)) == {
            "scope": scope,
            "page": "1",
            "sort": "date_asc",
            "size": "100",
            "timezone": "America/Chicago",
        }
    # A page drawn without a zone leaves the zone to report-v1.js.
    implicit = scope_links(ReportQuery(timezone_explicit=False))
    assert "timezone" not in implicit["current"]


def test_every_pair_is_drawn_by_the_shared_component():
    """The old pill links are gone: each view choice uses the component."""
    for path in sorted(TEMPLATES.rglob("*.html")):
        assert "choice-links" not in path.read_text(), path.name
    # Families counted only: the site's mode replaced Responses shown (#2324).
    assert (TEMPLATES / "response-dashboard.html").read_text().count(COMPONENT) == 1
    for name in CONVERTED:
        assert COMPONENT not in (TEMPLATES / name).read_text(), name
    # The Timeline's Production / Testing pair was removed (#1570).
    assert COMPONENT not in (TEMPLATES / "timeline.html").read_text()


def test_converted_loop_menus_stay_gone():
    """The directory's Responses shown was a menu built from a loop
    (#1535), which the written-option guard below cannot count, so the page
    is checked by name: no menu sends that choice, the
    template no longer reads the choice's options, and the view no longer
    hands them over. Since #2324 the site's mode decides, so the page
    writes no such field at all."""
    for name, (field, options, view) in CONVERTED.items():
        text = (TEMPLATES / name).read_text()
        for match in SELECT.finditer(text):
            assert f'name="{field}"' not in match.group(1), name
        assert options not in text, name
        assert f'"{options}"' not in (SOURCE / view).read_text(), view
        assert f'name="{field}"' not in text, name


def test_no_admin_template_draws_a_two_option_menu():
    """A choice between two views is a binary choice, never a two-option
    <select> (#1535). Only menus whose options are written out can be
    counted; a menu built from a loop or a tag is checked in review. Family
    portal pages (which extend the portal base) are outside the rule."""
    found = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        text = path.read_text()
        if FAMILY_PAGE.search(text):
            continue
        for match in SELECT.finditer(text):
            body = match.group(2)
            if re.search(r"\{%\s*(?:for|include)\b", body):
                continue
            if len(OPTION.findall(body)) != 2:
                continue
            select_id = re.search(r'\bid="([^"]+)"', match.group(1))
            key = f"{path.name}#{select_id.group(1) if select_id else '?'}"
            if key not in TWO_OPTION_SELECTS:
                found.append(key)
    assert found == []


def test_the_guard_sees_a_two_option_menu():
    """The guard's pattern finds a written-out two-option menu."""
    sample = '<select id="x"><option>A</option><option>B</option></select>'
    match = SELECT.search(sample)
    assert match and len(OPTION.findall(match.group(2))) == 2


def test_sent_mail_draws_the_shared_pair_as_post_segments():
    """Sent mail's Production / Testing (#1575) is the shared pair. Its
    Recipient is private filter state, so the segments are POST forms to
    the table's action (never links), each setting the filter form to what
    it applied."""
    text = (TEMPLATES / "deliveries.html").read_text()
    (include,) = re.findall(
        r"\{% include \"stewardship/components/segmented-choice.html\"[^%]*%\}", text
    )
    for part in ("action=table.action", "fields=mode_fields", 'name="mode"'):
        assert part in include, part
    assert "filters=True" in include and "_href" not in include


PAIR = "stewardship/components/choice-pair.html"
# Stored two-way settings drawn as the shared pair (ui-conventions, "Binary
# choices", stored two-way settings; #1962 review): each page and the names
# of the fields it draws so, which no longer appear as stacked radios or a
# loop-built menu.
STORED_PAIRS = {
    "report-email-entry.html": ("sends", "as_of", "preset", "frequency"),
}


def render_pair(**extra):
    """The stored setting's pair for Sends: Once | Repeating."""
    return render_to_string(
        PAIR,
        {
            "pair_id": "report-sends",
            "name": "sends",
            "legend": "Sends",
            "first_value": "once",
            "first_label": "Once",
            "second_value": "repeat",
            "second_label": "Repeating",
        }
        | extra,
    )


def test_a_stored_pair_is_a_labelled_group_of_two_radios():
    """A fieldset named by its legend around two native radios; the chosen
    one checked; a fixed setting disables the other segment in place and
    gives its reason in a tip; a refusal marks both radios and is shown in
    its line after the pair."""
    html = render_pair(chosen="repeat")
    assert '<fieldset class="choice-pair" id="report-sends"' in html
    assert "<legend" in html and ">Sends</legend>" in html
    assert html.count('type="radio"') == 2
    assert 'value="repeat" checked' in html
    assert "disabled" not in html and "toggletip" not in html
    fixed = render_pair(chosen="repeat", fixed=True, tip="It has sent.")
    assert re.search(r'value="once"[^>]*disabled', fixed)
    assert not re.search(r'value="repeat"[^>]*disabled', fixed)
    assert "It has sent." in fixed and "toggletip" in fixed
    refused = render_pair(chosen="repeat", errors=["Choose one."])
    assert refused.count('aria-invalid="true"') == 2
    assert 'id="report-sends_error">' in refused and "Choose one." in refused


def test_stored_two_way_settings_draw_the_shared_pair():
    """Each named field is drawn by the shared pair, never as a stacked
    radio (``class="choice"``) or a menu of its own."""
    for name, fields in STORED_PAIRS.items():
        text = (TEMPLATES / name).read_text()
        for field in fields:
            assert re.search(
                r'choice-pair\.html" with pair_id="[^"]+" name="' + field + '"', text
            ), (name, field)
            assert f'<input type="radio" name="{field}"' not in text, (name, field)
            for match in SELECT.finditer(text):
                assert f'name="{field}"' not in match.group(1), (name, field)
